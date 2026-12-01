"""Rehearse the full migration workflow using isolated loopback PostgreSQL databases."""

from __future__ import annotations

import getpass
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import psycopg
from psycopg import sql
from psycopg.types.json import Json


class RehearsalError(RuntimeError):
    pass


def local_database_uri(admin_uri: str, database: str) -> str:
    parsed = urlparse(admin_uri)
    return urlunparse(parsed._replace(path=f"/{database}"))


def create_database(admin_uri: str, database: str) -> None:
    with psycopg.connect(admin_uri, autocommit=True) as connection, connection.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))


def drop_database(admin_uri: str, database: str) -> None:
    with psycopg.connect(admin_uri, autocommit=True) as connection, connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
            (database,),
        )
        cursor.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(database)))


def run_step(command: list[str], cwd: Path, env: dict[str, str]) -> None:
    print(">", " ".join(command), flush=True)
    completed = subprocess.run(command, cwd=cwd, env=env, check=False)
    if completed.returncode:
        raise RehearsalError(f"Command failed with exit code {completed.returncode}: {command[1]}")


def seed_source(database_uri: str) -> None:
    with psycopg.connect(database_uri) as connection, connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO users (bloom_id, username, display_name, password_hash, created_at)
            VALUES
                ('BLM-TEST-0001', 'migration_seed_a', 'Migration Seed A', 'test-hash-a', now()),
                ('BLM-TEST-0002', 'migration_seed_b', 'Migration Seed B', 'test-hash-b', now())
            RETURNING id
            """
        )
        user_a, user_b = (row[0] for row in cursor.fetchall())
        cursor.execute(
            """
            INSERT INTO albums (owner_id, name, created_at)
            VALUES (%s, 'Migration Album', now()) RETURNING id
            """,
            (user_a,),
        )
        album_id = cursor.fetchone()[0]
        cursor.execute(
            """
            INSERT INTO flower_designs (owner_id, title, recipe, created_at, updated_at)
            VALUES (%s, 'Migration Flower', %s, now(), now())
            """,
            (user_a, Json({"format": "bloom-flower", "version": 1, "word": "migration"})),
        )
        cursor.execute(
            """
            INSERT INTO friendships (requester_id, addressee_id, status, created_at, responded_at)
            VALUES (%s, %s, 'accepted', now(), now())
            """,
            (user_a, user_b),
        )
        cursor.execute(
            """
            INSERT INTO media (owner_id, kind, storage_key, content_type, width, height, size_bytes, created_at)
            VALUES (%s, 'photo', 'migration-seed-photo', 'image/png', 1, 1, 68, now())
            RETURNING id
            """,
            (user_a,),
        )
        media_id = cursor.fetchone()[0]
        cursor.execute(
            """
            INSERT INTO projects (owner_id, title, mode, shared_recipe, layout, theme_state, created_at, updated_at)
            VALUES (%s, 'Migration Project', 'twin', %s, 'side-by-side', %s, now(), now())
            RETURNING id
            """,
            (
                user_a,
                Json({"format": "bloom-flower", "version": 1, "word": "together"}),
                Json({"theme": "seed"}),
            ),
        )
        project_id = cursor.fetchone()[0]
        cursor.execute(
            """
            INSERT INTO project_members (project_id, user_id, role, status, created_at)
            VALUES (%s, %s, 'owner', 'active', now()), (%s, %s, 'member', 'active', now())
            """,
            (project_id, user_a, project_id, user_b),
        )
        cursor.execute(
            """
            INSERT INTO contributions (project_id, user_id, items, updated_at)
            VALUES (%s, %s, %s, now())
            """,
            (project_id, user_a, Json([{"media_id": media_id}])),
        )
        cursor.execute(
            """
            INSERT INTO live_rooms (id, host_id, guest_id, status, created_at)
            VALUES ('migration-seed-room', %s, %s, 'open', now())
            """,
            (user_a, user_b),
        )
        cursor.execute(
            """
            INSERT INTO journal_entries (
                owner_id, entry_type, title, caption, notes, taken_at, recipe,
                photo_media_id, original_media_id, edit_state, project_id,
                participants, created_at, updated_at
            )
            VALUES (%s, 'photo', 'Migration Journal', 'Seeded record', '', now(), %s,
                    %s, %s, %s, %s, %s, now(), now())
            RETURNING id
            """,
            (
                user_a,
                Json({"format": "bloom-flower", "version": 1, "word": "memory"}),
                media_id,
                media_id,
                Json({"filter": "none"}),
                project_id,
                Json(["Migration Seed A", "Migration Seed B"]),
            ),
        )
        entry_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO album_entries (album_id, entry_id) VALUES (%s, %s)",
            (album_id, entry_id),
        )
        cursor.execute(
            """
            INSERT INTO live_captures (room_id, user_id, media_id, round_id, placement, created_at)
            VALUES ('migration-seed-room', %s, %s, 'migration-seed-round', %s, now())
            """,
            (user_a, media_id, Json({"x": 0.5, "y": 0.5})),
        )
        cursor.execute(
            "INSERT INTO media_blobs (key, data) VALUES ('migration-seed-blob', %s)",
            (b"disposable migration fixture",),
        )


def verify_seeded_data(database_uri: str) -> None:
    with psycopg.connect(database_uri) as connection, connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT u.username, f.status, d.title, a.name, j.title,
                   p.title, pm.status, c.items, m.storage_key, b.data
            FROM users AS u
            JOIN friendships AS f ON f.requester_id = u.id
            JOIN flower_designs AS d ON d.owner_id = u.id
            JOIN albums AS a ON a.owner_id = u.id
            JOIN album_entries AS ae ON ae.album_id = a.id
            JOIN journal_entries AS j ON j.id = ae.entry_id AND j.owner_id = u.id
            JOIN projects AS p ON p.id = j.project_id AND p.owner_id = u.id
            JOIN project_members AS pm ON pm.project_id = p.id AND pm.user_id = u.id
            JOIN contributions AS c ON c.project_id = p.id AND c.user_id = u.id
            JOIN media AS m ON m.id = j.photo_media_id
            JOIN media_blobs AS b ON b.key = 'migration-seed-blob'
            WHERE u.username = 'migration_seed_a'
            """
        )
        row = cursor.fetchone()
        expected = (
            "migration_seed_a",
            "accepted",
            "Migration Flower",
            "Migration Album",
            "Migration Journal",
            "Migration Project",
            "active",
            [{"media_id": 1}],
            "migration-seed-photo",
            b"disposable migration fixture",
        )
        if row is None or tuple(row) != expected:
            raise RehearsalError("Restored fixture values or linked relationships do not match.")
        cursor.execute(
            """
            SELECT count(*)
            FROM live_captures AS capture
            JOIN live_rooms AS room ON room.id = capture.room_id
            JOIN media AS media ON media.id = capture.media_id
            WHERE room.id = 'migration-seed-room'
              AND capture.round_id = 'migration-seed-round'
              AND media.storage_key = 'migration-seed-photo'
            """
        )
        if cursor.fetchone()[0] != 1:
            raise RehearsalError("Restored live-capture relationships do not match.")


def verify_data_hash_guard(database_uri: str, command: list[str], cwd: Path, env: dict[str, str]) -> None:
    with psycopg.connect(database_uri) as connection, connection.cursor() as cursor:
        cursor.execute(
            "UPDATE flower_designs SET title = 'Intentional Rehearsal Mutation' WHERE title = 'Migration Flower'"
        )
        if cursor.rowcount != 1:
            raise RehearsalError("Could not prepare the disposable data-hash guard check.")

    try:
        completed = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=False)
        if completed.returncode == 0 or "Data verification failed" not in completed.stderr:
            raise RehearsalError("The verifier did not detect a changed disposable row.")
        print("Per-table data hash guard detected the intentional test mutation.", flush=True)
    finally:
        with psycopg.connect(database_uri) as connection, connection.cursor() as cursor:
            cursor.execute(
                "UPDATE flower_designs SET title = 'Migration Flower' "
                "WHERE title = 'Intentional Rehearsal Mutation'"
            )
            if cursor.rowcount != 1:
                raise RehearsalError("Could not restore the disposable data-hash guard fixture.")


def main() -> int:
    admin_uri = os.getenv("BLOOM_TEST_POSTGRES_ADMIN_URL", "").strip()
    if not admin_uri:
        admin_uri = getpass.getpass("BLOOM_TEST_POSTGRES_ADMIN_URL (local disposable PostgreSQL; hidden): ").strip()
    parsed_admin = urlparse(admin_uri)
    if (
        parsed_admin.scheme not in {"postgres", "postgresql"}
        or parsed_admin.hostname not in {"localhost", "127.0.0.1", "::1"}
        or not parsed_admin.path.strip("/")
    ):
        print(
            "Refusing to run: BLOOM_TEST_POSTGRES_ADMIN_URL must point to a loopback PostgreSQL database.",
            file=sys.stderr,
        )
        return 2

    suffix = secrets.token_hex(6)
    source_name = f"bloom_mig_test_{suffix}_source"
    target_name = f"bloom_mig_test_{suffix}_target"
    created: list[str] = []
    backend_dir = Path(__file__).resolve().parents[1]
    migration_tool = backend_dir / "scripts" / "migrate_render_to_supabase.py"
    api_tool = backend_dir / "scripts" / "verify_supabase_operations.py"
    with tempfile.TemporaryDirectory(prefix="bloom-migration-rehearsal-") as temp_dir:
        dump_path = Path(temp_dir) / "source.dump"
        source_uri = local_database_uri(admin_uri, source_name)
        target_uri = local_database_uri(admin_uri, target_name)
        child_env = os.environ.copy()
        child_env.update(
            {
                "BLOOM_ENV": "testing",
                "BLOOM_AUTO_MIGRATE": "false",
                "BLOOM_SECRET_KEY": "disposable-migration-rehearsal-secret-key",
                "RENDER_DATABASE_URL": source_uri,
                "SUPABASE_DATABASE_URL": target_uri,
                "DATABASE_URL": source_uri,
            }
        )

        result = 0
        try:
            create_database(admin_uri, source_name)
            created.append(source_name)
            create_database(admin_uri, target_name)
            created.append(target_name)
            run_step(
                [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "0002"],
                backend_dir,
                child_env,
            )
            seed_source(source_uri)
            run_step(
                [
                    sys.executable,
                    str(migration_tool),
                    "backup",
                    "--dump",
                    str(dump_path),
                    "--confirm-quiesced",
                ],
                backend_dir,
                child_env,
            )
            run_step(
                [sys.executable, str(migration_tool), "restore", "--dump", str(dump_path)],
                backend_dir,
                child_env,
            )
            run_step([sys.executable, str(migration_tool), "migrate"], backend_dir, child_env)
            run_step(
                [sys.executable, str(migration_tool), "verify", "--dump", str(dump_path)],
                backend_dir,
                child_env,
            )
            verify_seeded_data(target_uri)
            verify_data_hash_guard(
                target_uri,
                [
                    sys.executable,
                    str(migration_tool),
                    "verify",
                    "--dump",
                    str(dump_path),
                ],
                backend_dir,
                child_env,
            )
            run_step(
                [
                    sys.executable,
                    str(migration_tool),
                    "verify",
                    "--dump",
                    str(dump_path),
                ],
                backend_dir,
                child_env,
            )
            run_step(
                [
                    sys.executable,
                    str(api_tool),
                    "--confirm-rollback-test",
                    "--allow-disposable-local",
                ],
                backend_dir,
                child_env,
            )
            print("Disposable PostgreSQL migration rehearsal passed.", flush=True)
        except (OSError, psycopg.Error, RehearsalError) as error:
            print(f"Disposable migration rehearsal failed: {error}", file=sys.stderr)
            result = 1
        finally:
            cleanup_failed = False
            for database in reversed(created):
                try:
                    drop_database(admin_uri, database)
                except psycopg.Error as error:
                    cleanup_failed = True
                    print(
                        f"Cleanup failed for disposable database {database}: {error}",
                        file=sys.stderr,
                    )
            if cleanup_failed:
                print("Remove the named disposable database(s) manually after inspection.", file=sys.stderr)
                result = 1
        return result


if __name__ == "__main__":
    raise SystemExit(main())
