"""Exercise the API against a migrated PostgreSQL database and roll back all writes."""

from __future__ import annotations

import getpass
import os
import secrets
import sys
from pathlib import Path
from urllib.parse import urlparse

if "--confirm-rollback-test" not in sys.argv:
    print("Pass --confirm-rollback-test; the script writes test records inside a transaction, then rolls them back.")
    raise SystemExit(2)

os.environ["BLOOM_ENV"] = "production"
os.environ["BLOOM_AUTO_MIGRATE"] = "false"
os.environ["BLOOM_COOKIE_SECURE"] = "false"
os.environ.setdefault("BLOOM_SECRET_KEY", "smoke-test-only-" + secrets.token_urlsafe(48))
if not os.environ.get("SUPABASE_DATABASE_URL"):
    os.environ["SUPABASE_DATABASE_URL"] = getpass.getpass(
        "SUPABASE_DATABASE_URL for migrated Supabase (input hidden): "
    ).strip()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
database_host = (urlparse(os.environ["SUPABASE_DATABASE_URL"]).hostname or "").lower()
allow_disposable_local = "--allow-disposable-local" in sys.argv
is_loopback = database_host in {"localhost", "127.0.0.1", "::1"}
database_name = urlparse(os.environ["SUPABASE_DATABASE_URL"]).path.lstrip("/")
is_disposable_local = (
    allow_disposable_local
    and is_loopback
    and database_name.startswith("bloom_mig_test_")
)
if "supabase" not in database_host and not is_disposable_local:
    print(
        "The database must be on Supabase, or loopback with --allow-disposable-local.",
        file=sys.stderr,
    )
    raise SystemExit(2)
os.environ["DATABASE_URL"] = os.environ["SUPABASE_DATABASE_URL"]

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.db import engine, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import User  # noqa: E402
from app.security import reset_login_rate  # noqa: E402


def main() -> int:
    if not os.getenv("DATABASE_URL"):
        print("Set SUPABASE_DATABASE_URL to the migrated Supabase URI in the environment.", file=sys.stderr)
        return 2

    connection = engine.connect()
    transaction = connection.begin()
    test_sessions = sessionmaker(
        bind=connection,
        autoflush=False,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )

    def transactional_db():
        session = test_sessions()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = transactional_db
    reset_login_rate()
    suffix = secrets.token_hex(5)
    username_a = f"verifya{suffix}"
    username_b = f"verifyb{suffix}"
    headers = {"X-Bloom-Client": "1"}
    try:
        with TestClient(app, headers=headers) as client_a, TestClient(app, headers=headers) as client_b:
            assert client_a.get("/api/health").status_code == 200
            alice = client_a.post(
                "/api/auth/register",
                json={"username": username_a, "display_name": "DB Check A", "password": "verify-password-123"},
            )
            assert alice.status_code == 201, alice.text
            bob = client_b.post(
                "/api/auth/register",
                json={"username": username_b, "display_name": "DB Check B", "password": "verify-password-123"},
            )
            assert bob.status_code == 201, bob.text

            friend_request = client_a.post("/api/friends/requests", json={"bloom_id": bob.json()["bloom_id"]})
            assert friend_request.status_code == 201, friend_request.text
            request_id = client_b.get("/api/friends").json()["incoming"][0]["request_id"]
            accepted = client_b.post(f"/api/friends/requests/{request_id}/accept")
            assert accepted.status_code == 200, accepted.text

            thread = client_a.post("/api/chats/dm", json={"bloom_id": bob.json()["bloom_id"]})
            assert thread.status_code == 201, thread.text
            message = client_a.post(
                f"/api/chats/{thread.json()['id']}/messages",
                json={"text": "PostgreSQL transaction smoke test"},
            )
            assert message.status_code == 201, message.text
            received = client_b.get(f"/api/chats/{thread.json()['id']}/messages")
            assert received.status_code == 200 and received.json()[0]["text"] == "PostgreSQL transaction smoke test"
            marked_read = client_b.post(f"/api/chats/{thread.json()['id']}/read")
            assert marked_read.status_code == 200, marked_read.text

            group = client_a.post(
                "/api/chats/group",
                json={"title": "DB Check", "member_bloom_ids": [bob.json()["bloom_id"]]},
            )
            assert group.status_code == 201 and len(group.json()["members"]) == 2, group.text

            updated = client_a.patch("/api/auth/me", json={"display_name": "DB Check Updated"})
            assert updated.status_code == 200 and updated.json()["display_name"] == "DB Check Updated", updated.text

        transaction.rollback()
        with engine.connect() as verify_connection:
            remaining = verify_connection.scalar(
                select(User.id).where(User.username.in_([username_a, username_b])).limit(1)
            )
        if remaining is not None:
            raise RuntimeError("Rollback verification failed; test records remain in the database.")
        print("PostgreSQL API smoke tests passed; all test writes were rolled back.")
        return 0
    except Exception as error:
        if transaction.is_active:
            transaction.rollback()
        print(f"PostgreSQL API smoke test failed: {error}", file=sys.stderr)
        return 1
    finally:
        app.dependency_overrides.pop(get_db, None)
        if transaction.is_active:
            transaction.rollback()
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
