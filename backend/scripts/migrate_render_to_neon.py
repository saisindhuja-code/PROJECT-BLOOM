"""Safe, non-destructive PostgreSQL backup, restore, and verification.

Run from backend/ with RENDER_DATABASE_URL and NEON_DATABASE_URL set.
NEON_DATABASE_URL must be Neon's direct connection string (host without "-pooler"):
pg_restore and schema checks need a real session, not the transaction pooler.
This script never changes or drops objects on the Render source database.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import psycopg
from psycopg import sql

MANIFEST_VERSION = 3


class MigrationError(RuntimeError):
    pass


def manifest_path(dump_path: Path) -> Path:
    return dump_path.with_suffix(dump_path.suffix + ".manifest.json")


def required_uri(variable: str) -> str:
    value = os.getenv(variable, "").strip()
    if not value:
        value = getpass.getpass(f"{variable} (input hidden): ").strip()
    if not value:
        raise MigrationError(f"{variable} is required.")
    if value.startswith("postgresql+psycopg://"):
        value = "postgresql://" + value[len("postgresql+psycopg://") :]
    parsed = urlparse(value)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname or not parsed.path.strip("/"):
        raise MigrationError(f"{variable} must be a PostgreSQL connection URI.")
    if variable == "NEON_DATABASE_URL" and "-pooler." in parsed.hostname:
        raise MigrationError(
            "NEON_DATABASE_URL must be Neon's direct connection string (turn off connection pooling "
            "in the Neon Connect dialog; the host must not contain -pooler)."
        )
    return value


def pg_environment(uri: str) -> dict[str, str]:
    parsed = urlparse(uri)
    query = parse_qs(parsed.query)
    env = os.environ.copy()
    env.update(
        {
            "PGHOST": parsed.hostname or "",
            "PGPORT": str(parsed.port or 5432),
            "PGUSER": unquote(parsed.username or ""),
            "PGDATABASE": unquote(parsed.path.lstrip("/")),
            "PGPASSWORD": unquote(parsed.password or ""),
            "PGSSLMODE": query.get("sslmode", ["require"])[0],
        }
    )
    for uri_key, pg_key in (
        ("sslrootcert", "PGSSLROOTCERT"),
        ("sslcert", "PGSSLCERT"),
        ("sslkey", "PGSSLKEY"),
        ("channel_binding", "PGCHANNELBINDING"),
    ):
        if query.get(uri_key):
            env[pg_key] = query[uri_key][0]
    return env


def connect(uri: str):
    return psycopg.connect(uri, connect_timeout=15)


def assert_distinct_databases(source_uri: str, target_uri: str) -> None:
    source = urlparse(source_uri)
    target = urlparse(target_uri)
    source_identity = (source.hostname, source.port or 5432, unquote(source.path.lstrip("/")))
    target_identity = (target.hostname, target.port or 5432, unquote(target.path.lstrip("/")))
    if source_identity == target_identity:
        raise MigrationError("Source and target identify the same database; refusing to restore.")


def table_data_sha256(
    connection,
    schema: str,
    table: str,
    columns: list[str],
    ordinal: int,
) -> str:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT key_column.column_name
            FROM information_schema.table_constraints AS primary_key
            JOIN information_schema.key_column_usage AS key_column
              ON key_column.constraint_catalog = primary_key.constraint_catalog
             AND key_column.constraint_schema = primary_key.constraint_schema
             AND key_column.constraint_name = primary_key.constraint_name
             AND key_column.table_schema = primary_key.table_schema
             AND key_column.table_name = primary_key.table_name
            WHERE primary_key.constraint_type = 'PRIMARY KEY'
              AND primary_key.table_schema = %s
              AND primary_key.table_name = %s
            ORDER BY key_column.ordinal_position
            """,
            (schema, table),
        )
        primary_key_columns = [row[0] for row in cursor.fetchall()]
    if not primary_key_columns:
        raise MigrationError(f"Cannot verify row data for {schema}.{table}: a primary key is required.")

    statement = sql.SQL("SELECT {} FROM {}.{} ORDER BY {}").format(
        sql.SQL(", ").join(map(sql.Identifier, columns)),
        sql.Identifier(schema),
        sql.Identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, primary_key_columns)),
    )
    digest = hashlib.sha256()
    with connection.cursor(name=f"bloom_migration_hash_{ordinal}") as cursor:
        cursor.execute(statement)
        for row in cursor:
            digest.update(json.dumps(row, default=str, sort_keys=True, separators=(",", ":")).encode("utf-8"))
            digest.update(b"\n")
    return digest.hexdigest()


def snapshot(
    uri: str,
    *,
    include_data_hashes: bool = False,
    data_columns: dict[str, dict[str, dict[str, object]]] | None = None,
) -> dict[str, object]:
    counts: dict[str, int] = {}
    foreign_keys: list[dict[str, str]] = []
    columns: dict[str, dict[str, dict[str, object]]] = {}
    constraints: dict[str, list[dict[str, object]]] = {}
    indexes: dict[str, list[dict[str, str]]] = {}
    data_sha256: dict[str, str] = {}
    with connect(uri) as connection, connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT table_schema, table_name
            FROM information_schema.tables
            WHERE table_type = 'BASE TABLE'
              AND table_schema NOT IN ('pg_catalog', 'information_schema')
            ORDER BY table_schema, table_name
            """
        )
        tables = cursor.fetchall()
        for schema, table in tables:
            cursor.execute(
                sql.SQL("SELECT count(*) FROM {}.{}").format(
                    sql.Identifier(schema), sql.Identifier(table)
                )
            )
            counts[f"{schema}.{table}"] = cursor.fetchone()[0]

        cursor.execute(
            """
            SELECT table_schema, table_name, column_name, data_type, udt_name,
                   is_nullable, character_maximum_length, numeric_precision,
                   datetime_precision, column_default
            FROM information_schema.columns
            WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
            ORDER BY table_schema, table_name, ordinal_position
            """
        )
        for schema, table, column, data_type, udt_name, nullable, char_length, precision, datetime_precision, default in cursor.fetchall():
            columns.setdefault(f"{schema}.{table}", {})[column] = {
                "data_type": data_type,
                "udt_name": udt_name,
                "nullable": nullable == "YES",
                "character_maximum_length": char_length,
                "numeric_precision": precision,
                "datetime_precision": datetime_precision,
                "default": default,
            }

        cursor.execute(
            """
            SELECT table_ns.nspname, table_class.relname, constraint_row.conname,
                   constraint_row.contype, pg_get_constraintdef(constraint_row.oid),
                   constraint_row.convalidated
            FROM pg_constraint AS constraint_row
            JOIN pg_class AS table_class ON table_class.oid = constraint_row.conrelid
            JOIN pg_namespace AS table_ns ON table_ns.oid = table_class.relnamespace
            WHERE constraint_row.contype IN ('p', 'u', 'c', 'f')
              AND table_ns.nspname NOT IN ('pg_catalog', 'information_schema')
            ORDER BY table_ns.nspname, table_class.relname, constraint_row.conname
            """
        )
        for schema, table, name, kind, definition, validated in cursor.fetchall():
            key = f"{schema}.{table}"
            constraints.setdefault(key, []).append(
                {
                    "name": name,
                    "type": kind,
                    "definition": definition,
                    "validated": bool(validated),
                }
            )
            if kind == "f":
                foreign_keys.append(
                    {
                        "table": key,
                        "name": name,
                        "definition": definition,
                        "validated": "true" if validated else "false",
                    }
                )

        cursor.execute(
            """
            SELECT schemaname, tablename, indexname, indexdef
            FROM pg_indexes
            WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
            ORDER BY schemaname, tablename, indexname
            """
        )
        for schema, table, name, definition in cursor.fetchall():
            indexes.setdefault(f"{schema}.{table}", []).append(
                {"name": name, "definition": definition}
            )
        if include_data_hashes:
            for ordinal, (schema, table) in enumerate(tables):
                key = f"{schema}.{table}"
                if key == "public.alembic_version":
                    continue
                if data_columns is not None and key not in data_columns:
                    continue
                selected_columns = (data_columns or columns).get(key, {})
                if not selected_columns:
                    raise MigrationError(f"Cannot verify row data for {key}: no source columns were recorded.")
                data_sha256[key] = table_data_sha256(
                    connection,
                    schema,
                    table,
                    list(selected_columns),
                    ordinal,
                )
    return {
        "tables": counts,
        "foreign_keys": foreign_keys,
        "schema": {"columns": columns, "constraints": constraints, "indexes": indexes},
        "data_sha256": data_sha256,
    }


def run_pg_tool(name: str, args: list[str], uri: str) -> None:
    executable = shutil.which(name)
    if not executable:
        raise MigrationError(f"{name} is required. Install PostgreSQL command-line tools and retry.")
    try:
        completed = subprocess.run(
            [executable, *args],
            env=pg_environment(uri),
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError as error:
        raise MigrationError(f"Could not run {name}: {error}") from error
    if completed.returncode:
        detail = completed.stderr.strip() or f"exit code {completed.returncode}"
        raise MigrationError(f"{name} failed: {detail}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_manifest(dump_path: Path) -> dict[str, object]:
    sidecar = manifest_path(dump_path)
    if not dump_path.is_file() or not sidecar.is_file():
        raise MigrationError("The dump and its manifest must both exist.")
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise MigrationError(f"Could not read the backup manifest: {error}") from error
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("tables"), dict)
        or not isinstance(data.get("foreign_keys"), list)
        or not isinstance(data.get("schema"), dict)
        or not isinstance(data.get("data_sha256"), dict)
    ):
        raise MigrationError("Backup manifest is invalid; refusing to restore.")
    if data.get("format") != MANIFEST_VERSION or data.get("sha256") != sha256_file(dump_path):
        raise MigrationError("Backup checksum/version verification failed; refusing to restore.")
    return data


def backup(args: argparse.Namespace) -> None:
    if not args.confirm_quiesced:
        raise MigrationError("Stop writes to the Render app and pass --confirm-quiesced before backing up.")
    source = required_uri("RENDER_DATABASE_URL")
    dump_path = args.dump.expanduser().resolve()
    sidecar = manifest_path(dump_path)
    if dump_path.exists() or sidecar.exists():
        raise MigrationError(f"Refusing to overwrite an existing backup: {dump_path}")
    dump_path.parent.mkdir(parents=True, exist_ok=True)

    before = snapshot(source, include_data_hashes=True)
    try:
        run_pg_tool(
            "pg_dump",
            ["--format=custom", "--no-owner", "--no-acl", "--no-password", "--file", str(dump_path)],
            source,
        )
        after = snapshot(source, include_data_hashes=True)
    except (MigrationError, psycopg.Error):
        dump_path.unlink(missing_ok=True)
        raise
    if before != after:
        dump_path.unlink(missing_ok=True)
        raise MigrationError("Render data changed during backup. Keep the app quiesced and create a new backup.")

    manifest = {
        "format": MANIFEST_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "tables": before["tables"],
        "foreign_keys": before["foreign_keys"],
        "schema": before["schema"],
        "data_sha256": before["data_sha256"],
        "sha256": sha256_file(dump_path),
    }
    sidecar.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Backup created and checksummed: {dump_path}")
    print(f"Recorded {len(manifest['tables'])} table counts and {len(manifest['foreign_keys'])} foreign keys.")


def restore(args: argparse.Namespace) -> None:
    manifest = load_manifest(args.dump.expanduser().resolve())
    source = required_uri("RENDER_DATABASE_URL")
    target = required_uri("NEON_DATABASE_URL")
    assert_distinct_databases(source, target)
    verify_source_matches_backup(manifest, source)
    source_tables = set(manifest["tables"])
    target_snapshot = snapshot(target)
    collisions = source_tables.intersection(target_snapshot["tables"])
    if collisions:
        names = ", ".join(sorted(collisions))
        raise MigrationError(
            "Neon already contains tables from this backup. No changes were made. "
            f"Use a fresh/empty Neon database or branch; conflicts: {names}"
        )

    run_pg_tool(
        "pg_restore",
        [
            "--exit-on-error",
            "--no-owner",
            "--no-privileges",
            "--single-transaction",
            "--no-password",
            "--dbname",
            unquote(urlparse(target).path.lstrip("/")),
            str(args.dump.expanduser().resolve()),
        ],
        target,
    )
    print("Restore completed without cleaning or dropping target objects.")
    verify_snapshot(manifest, target)


def verify_snapshot(manifest: dict[str, object], target: str) -> None:
    expected_tables = manifest["tables"]
    expected_keys = set(expected_tables)
    source_unvalidated = [
        item["table"] + "." + item["name"]
        for item in manifest["foreign_keys"]
        if item["validated"] != "true"
    ]
    if source_unvalidated:
        raise MigrationError(f"Source contains unvalidated foreign keys: {source_unvalidated}")
    actual = snapshot(
        target,
        include_data_hashes=True,
        data_columns=manifest["schema"]["columns"],
    )
    actual_tables = actual["tables"]
    missing = expected_keys - set(actual_tables)
    mismatched = {
        name: (expected_tables[name], actual_tables[name])
        for name in sorted(expected_keys.intersection(actual_tables))
        if expected_tables[name] != actual_tables[name]
    }
    if missing or mismatched:
        raise MigrationError(f"Verification failed. Missing tables: {sorted(missing)}; count mismatches: {mismatched}")

    expected_hashes = manifest["data_sha256"]
    actual_hashes = actual["data_sha256"]
    mismatched_hashes = {
        table: (expected_hashes[table], actual_hashes.get(table))
        for table in sorted(expected_keys.intersection(expected_hashes))
        if expected_hashes[table] != actual_hashes.get(table)
    }
    if mismatched_hashes:
        raise MigrationError(f"Data verification failed; per-table SHA-256 mismatches: {mismatched_hashes}")

    expected_fks = {
        (item["table"], item["name"], item["definition"])
        for item in manifest["foreign_keys"]
    }
    actual_fks = {
        (item["table"], item["name"], item["definition"])
        for item in actual["foreign_keys"]
    }
    missing_fks = expected_fks - actual_fks
    migrated_tables = expected_keys | {
        "public.chat_threads",
        "public.chat_memberships",
        "public.chat_messages",
    }
    unvalidated = [
        item["table"] + "." + item["name"]
        for item in actual["foreign_keys"]
        if item["table"] in migrated_tables and item["validated"] != "true"
    ]
    if missing_fks or unvalidated:
        raise MigrationError(f"Integrity verification failed. Missing foreign keys: {sorted(missing_fks)}; unvalidated: {unvalidated}")

    expected_schema = manifest["schema"]
    actual_schema = actual["schema"]
    allowed_nullable_relaxation = ("public.users", "password_hash")
    schema_errors: list[str] = []
    for table in sorted(expected_keys):
        source_columns = expected_schema["columns"].get(table, {})
        target_columns = actual_schema["columns"].get(table, {})
        for column, source_definition in source_columns.items():
            target_definition = target_columns.get(column)
            if target_definition is None:
                schema_errors.append(f"{table}.{column} is missing")
                continue
            for attribute, source_value in source_definition.items():
                target_value = target_definition.get(attribute)
                if (
                    (table, column) == allowed_nullable_relaxation
                    and attribute == "nullable"
                    and source_value is False
                    and target_value is True
                ):
                    continue
                if target_value != source_value:
                    schema_errors.append(
                        f"{table}.{column} {attribute} changed ({source_value!r} -> {target_value!r})"
                    )

        source_constraints = {
            (item["name"], item["type"], item["definition"], item["validated"])
            for item in expected_schema["constraints"].get(table, [])
        }
        target_constraints = {
            (item["name"], item["type"], item["definition"], item["validated"])
            for item in actual_schema["constraints"].get(table, [])
        }
        for missing_constraint in sorted(source_constraints - target_constraints):
            schema_errors.append(f"{table} constraint {missing_constraint[0]} is missing or changed")

        source_indexes = {
            (item["name"], item["definition"])
            for item in expected_schema["indexes"].get(table, [])
        }
        target_indexes = {
            (item["name"], item["definition"])
            for item in actual_schema["indexes"].get(table, [])
        }
        for missing_index in sorted(source_indexes - target_indexes):
            schema_errors.append(f"{table} index {missing_index[0]} is missing or changed")

    if schema_errors:
        raise MigrationError(f"Schema verification failed: {schema_errors}")

    print(
        f"Verified {len(expected_keys)} migrated tables, their columns/constraints/indexes, "
        f"and all {len(expected_fks)} source foreign keys."
    )
    print("Every migrated table has the same row count and per-table data hash; all target foreign keys are validated.")


def verify_source_matches_backup(manifest: dict[str, object], source: str) -> None:
    actual = snapshot(
        source,
        include_data_hashes=True,
        data_columns=manifest["schema"]["columns"],
    )
    if actual["tables"] != manifest["tables"]:
        raise MigrationError("Render row counts differ from the backup. Keep writes paused and take a new backup.")
    if actual["schema"] != manifest["schema"]:
        raise MigrationError("Render schema differs from the backup manifest; stop and investigate before restoring.")
    expected_hashes = manifest["data_sha256"]
    actual_hashes = actual["data_sha256"]
    mismatched = {
        table: (expected_hashes[table], actual_hashes.get(table))
        for table in sorted(expected_hashes)
        if expected_hashes[table] != actual_hashes.get(table)
    }
    if mismatched:
        raise MigrationError(f"Render data changed since backup; per-table SHA-256 mismatches: {mismatched}")


def verify(args: argparse.Namespace) -> None:
    manifest = load_manifest(args.dump.expanduser().resolve())
    source = required_uri("RENDER_DATABASE_URL")
    target = required_uri("NEON_DATABASE_URL")
    assert_distinct_databases(source, target)
    verify_source_matches_backup(manifest, source)
    verify_snapshot(manifest, target)


def migrate_target(_args: argparse.Namespace) -> None:
    target = required_uri("NEON_DATABASE_URL")
    env = os.environ.copy()
    env.update(
        {
            "BLOOM_ENV": "development",
            "BLOOM_ENV_FILE": ".env.local",
            "BLOOM_AUTO_MIGRATE": "false",
            "DATABASE_URL": target,
        }
    )
    backend_dir = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
        cwd=backend_dir,
        env=env,
        check=False,
    )
    if completed.returncode:
        raise MigrationError("Alembic failed on Neon. Render was not modified.")
    print("Alembic migrations applied to Neon only; Render was not modified.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    backup_parser = commands.add_parser("backup", help="Create a non-overwriting Render backup")
    backup_parser.add_argument("--dump", type=Path, required=True)
    backup_parser.add_argument("--confirm-quiesced", action="store_true")
    restore_parser = commands.add_parser("restore", help="Restore only into a Neon target without table collisions")
    restore_parser.add_argument("--dump", type=Path, required=True)
    verify_parser = commands.add_parser("verify", help="Compare source/target row counts and foreign keys")
    verify_parser.add_argument("--dump", type=Path, required=True)
    commands.add_parser("migrate", help="Apply current Alembic migrations to Neon only")
    args = parser.parse_args()
    try:
        {"backup": backup, "restore": restore, "verify": verify, "migrate": migrate_target}[args.command](args)
    except (MigrationError, psycopg.Error) as error:
        print(f"Migration stopped safely: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
