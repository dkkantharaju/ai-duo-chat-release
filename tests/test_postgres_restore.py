"""Real PostgreSQL restore coverage using CI's isolated PostgreSQL service."""
from __future__ import annotations

import os
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from restore_postgres_snapshot import restore_snapshot, validate_snapshot, get_restore_passphrase

TEST_DATABASE_URL = os.environ.get("TEST_POSTGRES_URL", "")


def _local_test_urls():
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_POSTGRES_URL is not configured")
    parsed = urlsplit(TEST_DATABASE_URL)
    if parsed.hostname not in {"localhost", "127.0.0.1"}:
        pytest.skip("Restore test only creates a database on a local CI PostgreSQL service")
    admin_url = urlunsplit((parsed.scheme, parsed.netloc, "/postgres", "", ""))
    database_name = f"ai_duo_restore_{uuid4().hex}"
    target_url = urlunsplit(
        (parsed.scheme, parsed.netloc, f"/{database_name}", "", "")
    )
    return admin_url, target_url, database_name


def _snapshot():
    user_hash = "a" * 64
    return {
        "format": "ai-duo-chat-postgres-data-snapshot-v1",
        "source_database": "ai_duo_chat_release_gate3_db",
        "exported_at_utc": "2026-12-29T00:00:00Z",
        "tables": {
            "usage_users": [
                {
                    "user_hash": user_hash,
                    "created_at": 1798500000,
                    "last_seen_at": 1798500300,
                }
            ],
            "usage_user_blocks": [
                {"user_hash": "b" * 64, "blocked_at": 1798500100}
            ],
            "usage_events": [
                {
                    "event_id": 11,
                    "user_hash": user_hash,
                    "event_type": "chat_turn",
                    "provider": None,
                    "created_at": 1798500200,
                    "utc_day": 20815,
                },
                {
                    "event_id": 12,
                    "user_hash": user_hash,
                    "event_type": "provider_call",
                    "provider": "gemini",
                    "created_at": 1798500250,
                    "utc_day": 20815,
                },
            ],
            "usage_denials": [
                {
                    "denial_id": 7,
                    "user_hash": user_hash,
                    "event_type": "provider_call",
                    "provider": "openai",
                    "denial_code": "provider_rate_limited",
                    "created_at": 1798500260,
                    "attempt_count": 3,
                }
            ],
            "usage_meta": [
                {"meta_key": "last_seen_epoch", "meta_value": 1798500300}
            ],
        },
    }


def test_encrypted_snapshot_restore_round_trip_in_isolated_postgres_database():
    admin_url, target_url, database_name = _local_test_urls()
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name))
        )

    try:
        doc = _snapshot()
        with psycopg.connect(target_url) as target:
            report = restore_snapshot(target, doc)
        assert report == {
            "database": database_name,
            "row_counts": {
                "usage_users": 1,
                "usage_user_blocks": 1,
                "usage_events": 2,
                "usage_denials": 1,
                "usage_meta": 1,
            },
        }

        with psycopg.connect(target_url) as target:
            with target.cursor() as cursor:
                cursor.execute(
                    "SELECT event_id FROM usage_events ORDER BY event_id"
                )
                assert [row[0] for row in cursor.fetchall()] == [11, 12]
                cursor.execute(
                    "SELECT nextval(pg_get_serial_sequence('usage_events', 'event_id'))"
                )
                assert cursor.fetchone()[0] == 13
                cursor.execute(
                    "SELECT nextval(pg_get_serial_sequence('usage_denials', 'denial_id'))"
                )
                assert cursor.fetchone()[0] == 8

            with pytest.raises(RuntimeError, match="not empty"):
                restore_snapshot(target, doc)

        populated_doc = dict(doc)
        populated_doc["source_database"] = database_name
        with psycopg.connect(target_url) as target:
            with pytest.raises(RuntimeError, match="source database"):
                restore_snapshot(target, populated_doc)
    finally:
        with psycopg.connect(admin_url, autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP DATABASE IF EXISTS {}").format(
                    sql.Identifier(database_name)
                )
            )



@pytest.mark.parametrize(
    "table",
    ["usage_users", "usage_user_blocks", "usage_events", "usage_denials"],
)
@pytest.mark.parametrize("invalid_hash", ["not-a-hash", "A" * 64, "a" * 63])
def test_restore_rejects_malformed_identity_hashes(table, invalid_hash):
    doc = _snapshot()
    doc["tables"][table][0]["user_hash"] = invalid_hash

    with pytest.raises(ValueError, match="identity hash"):
        validate_snapshot(doc)



def test_restore_passphrase_uses_environment_without_prompt(monkeypatch):
    monkeypatch.setenv("AI_DUO_RESTORE_PASSPHRASE", "test-only-passphrase")
    monkeypatch.setattr(
        "restore_postgres_snapshot.getpass.getpass",
        lambda _prompt: pytest.fail("Interactive prompt must not be used in CI"),
    )

    assert get_restore_passphrase() == "test-only-passphrase"


def test_restore_passphrase_rejects_empty_environment_value(monkeypatch):
    monkeypatch.setenv("AI_DUO_RESTORE_PASSPHRASE", "")

    with pytest.raises(ValueError, match="must not be empty"):
        get_restore_passphrase()
