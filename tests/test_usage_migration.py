"""Integration tests for the dry-run-first SQLite to PostgreSQL migration."""

import os
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import pytest

from duo_core import SQLiteUsageGuard
from migrate_usage_sqlite_to_postgres import migrate_sqlite_to_postgres
from postgres_usage import PostgresUsageGuard


def _isolated_postgres_schema(database_url):
    import psycopg
    from psycopg import sql

    schema = "usage_migration_" + uuid4().hex
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute(
            sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema))
        )

    parts = urlsplit(database_url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    query = [(key, value) for key, value in query if key != "options"]
    query.append(("options", f"-csearch_path={schema}"))
    scoped_url = urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )
    return scoped_url


@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL is not configured",
)
def test_usage_migration_dry_run_apply_and_refuse_nonempty_destination(tmp_path):
    database_url = _isolated_postgres_schema(os.environ["TEST_POSTGRES_URL"])
    identity_secret = "migration-test-identity-secret-at-least-32-bytes"
    source_path = tmp_path / "source-usage.sqlite3"
    source = SQLiteUsageGuard(
        source_path,
        identity_secret=identity_secret,
        user_turns_per_day=1,
        clock=lambda: 1_800_000_000,
    )

    alice = f"migration-alice-{uuid4().hex}@example.test"
    bob = f"migration-blocked-{uuid4().hex}@example.test"

    assert source.reserve_chat_turn(alice)[0]
    assert source.reserve_provider_call(alice, "openai")[0]
    assert not source.reserve_chat_turn(alice)[0]
    assert source.set_user_suspended(bob, True)
    assert not source.reserve_chat_turn(bob)[0]

    target = PostgresUsageGuard(database_url, identity_secret=identity_secret)
    before = target.admin_usage_snapshot(hours=24, top_n=10)

    dry_run = migrate_sqlite_to_postgres(
        str(source_path),
        database_url,
        apply=False,
    )
    assert dry_run["mode"] == "dry_run"
    assert dry_run["destination_writes"] == 0
    assert dry_run["rows_to_copy"]["usage_users"] == 1
    assert dry_run["rows_to_copy"]["usage_user_blocks"] == 1
    assert dry_run["rows_to_copy"]["usage_events"] == 2
    assert dry_run["rows_to_copy"]["usage_denials"] == 2

    after_dry_run = target.admin_usage_snapshot(hours=24, top_n=10)
    assert after_dry_run["chat_turns"] == before["chat_turns"] == 0
    assert after_dry_run["denied_attempts"] == before["denied_attempts"] == 0

    applied = migrate_sqlite_to_postgres(
        str(source_path),
        database_url,
        apply=True,
    )
    assert applied["mode"] == "applied"
    assert applied["rows_copied"]["usage_users"] == 1
    assert applied["rows_copied"]["usage_user_blocks"] == 1
    assert applied["rows_copied"]["usage_events"] == 2
    assert applied["rows_copied"]["usage_denials"] == 2
    assert applied["target"]["counts"]["usage_meta"] == 1

    migrated = PostgresUsageGuard(database_url, identity_secret=identity_secret)
    assert migrated.is_user_suspended(bob)
    snapshot = migrated.admin_usage_snapshot(hours=24, top_n=10)
    assert snapshot["chat_turns"] == 1
    assert snapshot["openai_calls"] == 1
    assert snapshot["denied_attempts"] == 2
    assert any(row["reason"] == "user_daily_limit" for row in snapshot["denial_reasons"])
    assert any(row["reason"] == "account_suspended" for row in snapshot["denial_reasons"])
    assert all("@" not in row["user_id"] for row in snapshot["top_users"])

    # Serial sequences must continue after IDs have been copied.
    carol = f"migration-carol-{uuid4().hex}@example.test"
    assert migrated.reserve_chat_turn(carol)[0]

    with pytest.raises(ValueError, match="already contains usage records"):
        migrate_sqlite_to_postgres(
            str(source_path),
            database_url,
            apply=True,
        )

    # Account privacy deletion also removes a migrated suspension and telemetry.
    assert migrated.delete_user_data(bob) == 2
    assert not migrated.is_user_suspended(bob)


def test_migration_inspection_rejects_non_sqlite_files(tmp_path):
    source_path = Path(tmp_path) / "not-a-database.sqlite3"
    source_path.write_text("not a SQLite database", encoding="utf-8")

    with pytest.raises(Exception):
        migrate_sqlite_to_postgres(
            str(source_path),
            "postgresql://not-used@example.test/unused",
            apply=False,
        )

@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL is not configured",
)
def test_migration_supports_legacy_sqlite_schema_without_blocks_or_attempt_count(tmp_path):
    import sqlite3
    import time

    database_url = _isolated_postgres_schema(os.environ["TEST_POSTGRES_URL"])
    source_path = Path(tmp_path) / "legacy-usage.sqlite3"
    user_hash = "a" * 64
    now = int(time.time())

    with sqlite3.connect(source_path) as connection:
        connection.executescript(
            """
            CREATE TABLE usage_users (
                user_hash TEXT PRIMARY KEY,
                created_at INTEGER NOT NULL,
                last_seen_at INTEGER NOT NULL
            );
            CREATE TABLE usage_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_hash TEXT NOT NULL,
                event_type TEXT NOT NULL,
                provider TEXT,
                created_at INTEGER NOT NULL,
                utc_day INTEGER NOT NULL
            );
            CREATE TABLE usage_denials (
                denial_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_hash TEXT NOT NULL,
                event_type TEXT NOT NULL,
                provider TEXT,
                denial_code TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE usage_meta (
                meta_key TEXT PRIMARY KEY,
                meta_value INTEGER NOT NULL
            );
            """
        )
        connection.execute(
            "INSERT INTO usage_users VALUES (?, ?, ?)",
            (user_hash, now, now),
        )
        connection.execute(
            "INSERT INTO usage_events VALUES (1, ?, 'chat_turn', NULL, ?, ?)",
            (user_hash, now, now // 86400),
        )
        connection.execute(
            "INSERT INTO usage_denials VALUES (1, ?, 'chat_turn', NULL, 'user_daily_limit', ?)",
            (user_hash, now),
        )
        connection.execute(
            "INSERT INTO usage_meta VALUES ('last_seen_epoch', ?)",
            (now,),
        )

    identity_secret = "legacy-migration-test-secret-at-least-32-bytes"

    preview = migrate_sqlite_to_postgres(
        str(source_path), database_url, apply=False
    )
    assert preview["target"]["schema_initialized"] is False
    assert preview["destination_writes"] == 0
    assert preview["rows_to_copy"]["usage_user_blocks"] == 0
    assert preview["rows_to_copy"]["usage_denials"] == 1

    result = migrate_sqlite_to_postgres(
        str(source_path), database_url, apply=True
    )
    assert result["mode"] == "applied"
    assert result["rows_copied"]["usage_denials"] == 1

    target = PostgresUsageGuard(database_url, identity_secret=identity_secret)
    snapshot = target.admin_usage_snapshot(hours=1, top_n=10)
    assert snapshot["chat_turns"] == 1
    assert snapshot["denied_attempts"] == 1
    assert snapshot["denial_reasons"] == [
        {"reason": "user_daily_limit", "count": 1}
    ]

