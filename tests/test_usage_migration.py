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
