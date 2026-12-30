"""Restore an encrypted AI Duo Chat usage snapshot into a new, empty PostgreSQL DB.

This is an operational utility; it is not imported by the Streamlit app.
Required for the command: psycopg 3 and cryptography.
Required environment variable: AI_DUO_RESTORE_DATABASE_URL.
"""
from __future__ import annotations

import getpass
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

MAGIC = b"AIDUO1"
AAD = b"AI-DUO-CHAT-DB-SNAPSHOT-v1"
TABLES = (
    "usage_users",
    "usage_user_blocks",
    "usage_events",
    "usage_denials",
    "usage_meta",
)
COLUMNS = {
    "usage_users": ("user_hash", "created_at", "last_seen_at"),
    "usage_user_blocks": ("user_hash", "blocked_at"),
    "usage_events": (
        "event_id", "user_hash", "event_type", "provider", "created_at", "utc_day"
    ),
    "usage_denials": (
        "denial_id", "user_hash", "event_type", "provider", "denial_code",
        "created_at", "attempt_count"
    ),
    "usage_meta": ("meta_key", "meta_value"),
}

IDENTITY_HASH = re.compile(r"^[0-9a-f]{64}$")


DDL = (
    """CREATE TABLE IF NOT EXISTS usage_users (
        user_hash TEXT PRIMARY KEY, created_at BIGINT NOT NULL, last_seen_at BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS usage_user_blocks (
        user_hash TEXT PRIMARY KEY, blocked_at BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS usage_events (
        event_id BIGSERIAL PRIMARY KEY,
        user_hash TEXT NOT NULL,
        event_type TEXT NOT NULL CHECK (event_type IN ('chat_turn', 'provider_call')),
        provider TEXT,
        created_at BIGINT NOT NULL,
        utc_day BIGINT NOT NULL,
        FOREIGN KEY (user_hash) REFERENCES usage_users(user_hash)
    )""",
    """CREATE INDEX IF NOT EXISTS idx_usage_events_user_minute
        ON usage_events(user_hash, event_type, provider, created_at)""",
    """CREATE INDEX IF NOT EXISTS idx_usage_events_global_minute
        ON usage_events(event_type, provider, created_at)""",
    """CREATE INDEX IF NOT EXISTS idx_usage_events_user_day
        ON usage_events(user_hash, event_type, provider, utc_day)""",
    """CREATE INDEX IF NOT EXISTS idx_usage_events_global_day
        ON usage_events(event_type, provider, utc_day)""",
    """CREATE TABLE IF NOT EXISTS usage_denials (
        denial_id BIGSERIAL PRIMARY KEY,
        user_hash TEXT NOT NULL,
        event_type TEXT NOT NULL,
        provider TEXT,
        denial_code TEXT NOT NULL,
        created_at BIGINT NOT NULL,
        attempt_count BIGINT NOT NULL DEFAULT 1
    )""",
    """CREATE INDEX IF NOT EXISTS idx_usage_denials_created
        ON usage_denials(created_at)""",
    """CREATE INDEX IF NOT EXISTS idx_usage_denials_user_created
        ON usage_denials(user_hash, created_at)""",
    """CREATE TABLE IF NOT EXISTS usage_meta (
        meta_key TEXT PRIMARY KEY, meta_value BIGINT NOT NULL
    )""",
    """ALTER TABLE usage_denials
        ADD COLUMN IF NOT EXISTS attempt_count BIGINT NOT NULL DEFAULT 1""",
)


def validate_snapshot(doc: dict) -> None:
    """Reject unknown, incomplete, or structurally invalid snapshot documents."""
    if not isinstance(doc, dict):
        raise ValueError("Backup document must be an object.")
    if doc.get("format") != "ai-duo-chat-postgres-data-snapshot-v1":
        raise ValueError("Snapshot format is not recognized.")
    if not isinstance(doc.get("source_database"), str) or not doc["source_database"]:
        raise ValueError("Snapshot source database is missing.")
    tables = doc.get("tables")
    if not isinstance(tables, dict) or set(tables) != set(TABLES):
        raise ValueError("Snapshot table set is incomplete.")
    for table in TABLES:
        rows = tables[table]
        if not isinstance(rows, list):
            raise ValueError(f"Invalid data for {table}.")
        for row in rows:
            if not isinstance(row, dict) or set(row) != set(COLUMNS[table]):
                raise ValueError(f"Unexpected columns in {table}; refusing restore.")
            if "user_hash" in row and (
                not isinstance(row["user_hash"], str)
                or not IDENTITY_HASH.fullmatch(row["user_hash"])
            ):
                raise ValueError(
                    f"Invalid pseudonymous identity hash in {table}; refusing restore."
                )


def decrypt_snapshot(path: Path, passphrase: str) -> dict:
    """Authenticate and decrypt a snapshot; a wrong passphrase fails closed."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    blob = path.read_bytes()
    if len(blob) < 6 + 16 + 12 + 16 or blob[:6] != MAGIC:
        raise ValueError("Unsupported or damaged backup file.")
    salt, nonce, ciphertext = blob[6:22], blob[22:34], blob[34:]
    key = Scrypt(salt=salt, length=32, n=2**14, r=8, p=1).derive(
        passphrase.encode("utf-8")
    )
    plaintext = AESGCM(key).decrypt(nonce, ciphertext, AAD)
    doc = json.loads(plaintext)
    validate_snapshot(doc)
    return doc


def restore_snapshot(connection, doc: dict) -> dict:
    """Restore into an empty database using an existing psycopg connection.

    The caller owns the connection transaction. Any exception must be allowed
    to escape the connection context so psycopg rolls back the whole restore.
    """
    validate_snapshot(doc)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_database(), current_setting('server_version_num')"
        )
        target_name, version_num = cursor.fetchone()
        if target_name == doc["source_database"]:
            raise RuntimeError("Refusing restore into the source database.")
        if int(version_num) < 130000:
            raise RuntimeError("Target PostgreSQL version must be 13 or newer.")

        cursor.execute(
            """SELECT table_name FROM information_schema.tables
               WHERE table_schema='public' AND table_name = ANY(%s)""",
            (list(TABLES),),
        )
        existing = {row[0] for row in cursor.fetchall()}
        for table in existing:
            cursor.execute(f'SELECT COUNT(*) FROM "{table}"')
            if cursor.fetchone()[0] != 0:
                raise RuntimeError(
                    f"Target table {table} is not empty; no changes were made."
                )

        for statement in DDL:
            cursor.execute(statement)

        for table in TABLES:
            rows = doc["tables"][table]
            if not rows:
                continue
            columns = COLUMNS[table]
            column_sql = ", ".join(f'"{column}"' for column in columns)
            placeholders = ", ".join(["%s"] * len(columns))
            statement = f'INSERT INTO "{table}" ({column_sql}) VALUES ({placeholders})'
            cursor.executemany(
                statement,
                [tuple(row[column] for column in columns) for row in rows],
            )

        cursor.execute(
            """SELECT setval(
                pg_get_serial_sequence('usage_events', 'event_id'),
                GREATEST(COALESCE((SELECT MAX(event_id) FROM usage_events), 1), 1),
                EXISTS(SELECT 1 FROM usage_events)
            )"""
        )
        cursor.execute(
            """SELECT setval(
                pg_get_serial_sequence('usage_denials', 'denial_id'),
                GREATEST(COALESCE((SELECT MAX(denial_id) FROM usage_denials), 1), 1),
                EXISTS(SELECT 1 FROM usage_denials)
            )"""
        )

        actual = {}
        for table in TABLES:
            cursor.execute(f'SELECT COUNT(*) FROM "{table}"')
            actual[table] = cursor.fetchone()[0]
        expected = {table: len(doc["tables"][table]) for table in TABLES}
        if actual != expected:
            raise RuntimeError(
                "Post-restore row counts differ from the encrypted snapshot."
            )
    return {"database": target_name, "row_counts": actual}


def restore_to_database(database_url: str, doc: dict) -> dict:
    """Restore to the database URL supplied by the caller; never guesses a target."""
    import psycopg

    parsed = urlsplit(database_url)
    if parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname:
        raise ValueError("AI_DUO_RESTORE_DATABASE_URL is not a valid PostgreSQL URL.")
    target_name = parsed.path.lstrip("/").split("?", 1)[0]
    if target_name == doc.get("source_database"):
        raise RuntimeError("Refusing restore: target database name matches the source.")
    # Supabase shared Session pooler connections must use TLS. Enforce it
    # through psycopg so the connection URI need not carry an sslmode query.
    with psycopg.connect(
        database_url, connect_timeout=10, sslmode="require"
    ) as connection:
        return restore_snapshot(connection, doc)


def get_restore_passphrase() -> str:
    """Read a CI-injected passphrase or prompt securely for local use."""
    configured = os.environ.get("AI_DUO_RESTORE_PASSPHRASE")
    if configured is not None:
        if not configured:
            raise ValueError("AI_DUO_RESTORE_PASSPHRASE must not be empty.")
        return configured
    return getpass.getpass("Backup passphrase: ")


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python restore_postgres_snapshot.py <encrypted-backup.aes>")
        return 2
    database_url = os.environ.get("AI_DUO_RESTORE_DATABASE_URL", "").strip()
    if not database_url:
        print("Set AI_DUO_RESTORE_DATABASE_URL to a separate, empty target database.")
        return 2
    parsed = urlsplit(database_url)
    if parsed.scheme not in ("postgres", "postgresql") or not parsed.hostname:
        print("AI_DUO_RESTORE_DATABASE_URL is not a valid PostgreSQL URL.")
        return 2

    passphrase = get_restore_passphrase()
    doc = decrypt_snapshot(Path(sys.argv[1]), passphrase)
    result = restore_to_database(database_url, doc)
    print("Restore completed and row counts verified.")
    print("Target database:", result["database"])
    print("Row counts:", json.dumps(result["row_counts"], sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"Restore failed safely: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
