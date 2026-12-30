"""Safe, explicit migration of AI Duo Chat SQLite usage data to PostgreSQL.

The default mode is read-only dry-run. Applying a migration requires --apply.
The destination must be empty of usage records; this utility never overwrites
or merges a live PostgreSQL usage database.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

TABLES = (
    "usage_users",
    "usage_user_blocks",
    "usage_events",
    "usage_denials",
    "usage_meta",
)
MIGRATION_LOCK_KEY = 0x414944554F555341  # "AIDUOUSA"


def _open_source(path: str):
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError("The SQLite source database file does not exist.")
    uri = source.as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _inspect_sqlite_connection(connection, path: str) -> dict:
    """Validate an already-open, read-only SQLite snapshot."""
    table_names = {
        row["name"]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    required = {"usage_users", "usage_events", "usage_denials", "usage_meta"}
    missing = required - table_names
    if missing:
        raise ValueError(
            "The SQLite database is missing required usage tables: "
            + ", ".join(sorted(missing))
        )

    quick_check = connection.execute("PRAGMA quick_check").fetchone()[0]
    if quick_check != "ok":
        raise ValueError("The SQLite source database failed its integrity check.")

    foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
    if foreign_key_errors:
        raise ValueError("The SQLite source database has foreign-key integrity errors.")

    counts = {}
    for table in TABLES:
        if table not in table_names:
            counts[table] = 0
            continue
        counts[table] = connection.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]

    denial_columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(usage_denials)")
    }
    source_meta = {
        row["meta_key"]: row["meta_value"]
        for row in connection.execute(
            "SELECT meta_key, meta_value FROM usage_meta"
        ).fetchall()
    }
    if "last_seen_epoch" not in source_meta:
        raise ValueError("The SQLite source has no usage clock metadata.")

    return {
        "source": str(Path(path).expanduser().resolve()),
        "counts": counts,
        "has_suspension_table": "usage_user_blocks" in table_names,
        "has_denial_attempt_count": "attempt_count" in denial_columns,
        "last_seen_epoch": int(source_meta["last_seen_epoch"]),
    }


def inspect_sqlite_source(path: str) -> dict:
    """Read and validate the SQLite source without modifying it."""
    connection = _open_source(path)
    try:
        connection.execute("BEGIN")
        return _inspect_sqlite_connection(connection, path)
    finally:
        connection.close()

def _postgres_connect(database_url: str):
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError(
            "PostgreSQL migration requires psycopg[binary] from requirements.txt."
        ) from exc
    return psycopg.connect(database_url, connect_timeout=10)


def _ensure_target_schema(connection):
    """Create the same usage schema used by PostgresUsageGuard."""
    statements = (
        """
        CREATE TABLE IF NOT EXISTS usage_users (
            user_hash TEXT PRIMARY KEY,
            created_at BIGINT NOT NULL,
            last_seen_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS usage_user_blocks (
            user_hash TEXT PRIMARY KEY,
            blocked_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS usage_events (
            event_id BIGSERIAL PRIMARY KEY,
            user_hash TEXT NOT NULL,
            event_type TEXT NOT NULL CHECK (
                event_type IN ('chat_turn', 'provider_call')
            ),
            provider TEXT,
            created_at BIGINT NOT NULL,
            utc_day BIGINT NOT NULL,
            FOREIGN KEY (user_hash) REFERENCES usage_users(user_hash)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_usage_events_user_minute
            ON usage_events(user_hash, event_type, provider, created_at)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_usage_events_global_minute
            ON usage_events(event_type, provider, created_at)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_usage_events_user_day
            ON usage_events(user_hash, event_type, provider, utc_day)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_usage_events_global_day
            ON usage_events(event_type, provider, utc_day)
        """,
        """
        CREATE TABLE IF NOT EXISTS usage_denials (
            denial_id BIGSERIAL PRIMARY KEY,
            user_hash TEXT NOT NULL,
            event_type TEXT NOT NULL,
            provider TEXT,
            denial_code TEXT NOT NULL,
            created_at BIGINT NOT NULL,
            attempt_count BIGINT NOT NULL DEFAULT 1
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_usage_denials_created
            ON usage_denials(created_at)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_usage_denials_user_created
            ON usage_denials(user_hash, created_at)
        """,
        """
        CREATE TABLE IF NOT EXISTS usage_meta (
            meta_key TEXT PRIMARY KEY,
            meta_value BIGINT NOT NULL
        )
        """,
        """
        INSERT INTO usage_meta(meta_key, meta_value)
        VALUES ('last_seen_epoch', 0)
        ON CONFLICT (meta_key) DO NOTHING
        """,
        """
        ALTER TABLE usage_denials
        ADD COLUMN IF NOT EXISTS attempt_count BIGINT NOT NULL DEFAULT 1
        """,
    )
    for statement in statements:
        connection.execute(statement)


def _executemany(connection, statement: str, rows):
    """Bulk insert with Psycopg 3's cursor-level executemany API."""
    if not rows:
        return
    with connection.cursor() as cursor:
        cursor.executemany(statement, rows)


def _target_state(connection) -> dict:
    exists = {
        row[0]
        for row in connection.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = current_schema()
              AND table_name = ANY(%s)
            """,
            (list(TABLES),),
        ).fetchall()
    }
    if not exists:
        return {"schema_initialized": False, "counts": {}}
    present_but_missing = set(TABLES) - exists
    if present_but_missing:
        raise ValueError(
            "The PostgreSQL database contains a partial usage schema: "
            + ", ".join(sorted(present_but_missing))
        )

    counts = {}
    for table in TABLES:
        counts[table] = connection.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()[0]
    return {"schema_initialized": True, "counts": counts}


def _load_source_rows(connection, source_info: dict) -> dict:
    rows = {}
    for table in TABLES:
        if table == "usage_user_blocks" and not source_info["has_suspension_table"]:
            rows[table] = []
            continue
        if table == "usage_denials" and not source_info["has_denial_attempt_count"]:
            rows[table] = [
                tuple(row) + (1,)
                for row in connection.execute(
                    """
                    SELECT denial_id, user_hash, event_type, provider,
                           denial_code, created_at
                    FROM usage_denials ORDER BY denial_id
                    """
                ).fetchall()
            ]
            continue
        rows[table] = [
            tuple(row)
            for row in connection.execute(
                f"SELECT * FROM {table} ORDER BY 1"
            ).fetchall()
        ]
    return rows


def migrate_sqlite_to_postgres(
    sqlite_path: str,
    database_url: str,
    *,
    apply: bool = False,
) -> dict:
    """Inspect or migrate. The default path performs no writes to either DB."""
    if not isinstance(database_url, str) or not database_url.strip():
        raise ValueError("A PostgreSQL connection URL is required.")
    source = _open_source(sqlite_path)
    try:
        source.execute("BEGIN")
        source_info = _inspect_sqlite_connection(source, sqlite_path)
        rows = _load_source_rows(source, source_info)
        for table in TABLES:
            if len(rows[table]) != source_info["counts"][table]:
                raise RuntimeError(
                    f"SQLite snapshot row count changed while reading {table}."
                )
    finally:
        source.close()

    with _postgres_connect(database_url) as connection:
        if not apply:
            target = _target_state(connection)
            if target["schema_initialized"]:
                existing_usage_counts = {
                    table: count
                    for table, count in target["counts"].items()
                    if table != "usage_meta"
                }
                if any(existing_usage_counts.values()):
                    raise ValueError(
                        "The PostgreSQL destination already contains usage records. "
                        "Migration stopped without changing either database."
                    )
                destination_meta_keys = {
                    row[0]
                    for row in connection.execute(
                        "SELECT meta_key FROM usage_meta"
                    ).fetchall()
                }
                if destination_meta_keys - {"last_seen_epoch"}:
                    raise ValueError(
                        "The PostgreSQL destination contains additional usage metadata. "
                        "Migration stopped without changing either database."
                    )
            return {
                "mode": "dry_run",
                "source": source_info,
                "target": target,
                "rows_to_copy": {
                    table: len(rows[table]) for table in TABLES
                },
                "destination_writes": 0,
            }

        with connection.transaction():
            connection.execute(
                "SELECT pg_advisory_xact_lock(%s)",
                (MIGRATION_LOCK_KEY,),
            )
            _ensure_target_schema(connection)
            target = _target_state(connection)
            if any(target["counts"].get(table, 0) for table in (
                "usage_users",
                "usage_user_blocks",
                "usage_events",
                "usage_denials",
            )):
                raise ValueError(
                    "The PostgreSQL destination already contains usage records. "
                    "Migration stopped without modifying existing records."
                )
            destination_meta_keys = {
                row[0]
                for row in connection.execute(
                    "SELECT meta_key FROM usage_meta"
                ).fetchall()
            }
            if destination_meta_keys - {"last_seen_epoch"}:
                raise ValueError(
                    "The PostgreSQL destination contains additional usage metadata. "
                    "Migration stopped without modifying existing records."
                )

            users = rows["usage_users"]
            blocks = rows["usage_user_blocks"]
            events = rows["usage_events"]
            denials = rows["usage_denials"]
            meta = rows["usage_meta"]

            if users:
                _executemany(
                    connection,
                    """
                    INSERT INTO usage_users(user_hash, created_at, last_seen_at)
                    VALUES (%s, %s, %s)
                    """,
                    users,
                )
            if blocks:
                _executemany(
                    connection,
                    """
                    INSERT INTO usage_user_blocks(user_hash, blocked_at)
                    VALUES (%s, %s)
                    """,
                    blocks,
                )
            if events:
                _executemany(
                    connection,
                    """
                    INSERT INTO usage_events(
                        event_id, user_hash, event_type, provider, created_at, utc_day
                    ) VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    events,
                )
            if denials:
                _executemany(
                    connection,
                    """
                    INSERT INTO usage_denials(
                        denial_id, user_hash, event_type, provider,
                        denial_code, created_at, attempt_count
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    denials,
                )

            for meta_key, meta_value in meta:
                connection.execute(
                    """
                    INSERT INTO usage_meta(meta_key, meta_value)
                    VALUES (%s, %s)
                    ON CONFLICT (meta_key) DO UPDATE SET
                        meta_value = GREATEST(usage_meta.meta_value, excluded.meta_value)
                    """,
                    (meta_key, meta_value),
                )
            for table, column in (
                ("usage_events", "event_id"),
                ("usage_denials", "denial_id"),
            ):
                connection.execute(
                    f"""
                    SELECT setval(
                        pg_get_serial_sequence('{table}', '{column}'),
                        GREATEST(COALESCE(MAX({column}), 1), 1),
                        COUNT(*) > 0
                    )
                    FROM {table}
                    """
                )

            final_counts = {
                table: connection.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0]
                for table in TABLES
            }
            expected = {table: len(rows[table]) for table in TABLES}
            for table in TABLES:
                if final_counts[table] != expected[table]:
                    raise RuntimeError(
                        f"Post-migration row count mismatch for {table}; transaction rolled back."
                    )

        return {
            "mode": "applied",
            "source": source_info,
            "target": {"schema_initialized": True, "counts": final_counts},
            "rows_copied": {table: len(rows[table]) for table in TABLES},
            "destination_writes": sum(len(rows[table]) for table in TABLES),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sqlite-path", required=True)
    parser.add_argument(
        "--postgres-url",
        default=None,
        help="Defaults to AI_DUO_USAGE_DATABASE_URL.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Perform the migration. Without this flag the command is a read-only dry-run.",
    )
    args = parser.parse_args()

    import os

    database_url = args.postgres_url or os.environ.get("AI_DUO_USAGE_DATABASE_URL")
    if not database_url:
        parser.error("Supply --postgres-url or set AI_DUO_USAGE_DATABASE_URL.")

    result = migrate_sqlite_to_postgres(
        args.sqlite_path,
        database_url,
        apply=args.apply,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    if not args.apply:
        print(
            "Dry-run only: no destination rows were written. "
            "Review the counts, stop app traffic, back up both databases, "
            "then rerun with --apply during a maintenance window."
        )


if __name__ == "__main__":
    main()
