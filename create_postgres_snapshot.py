"""Create an encrypted, transaction-consistent AI Duo Chat usage-data snapshot.

This exports the five application usage tables only; it is not a full pg_dump.
It is designed to pair with restore_postgres_snapshot.py.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import sys
from pathlib import Path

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


def validate_snapshot(document: dict) -> None:
    if not isinstance(document, dict) or document.get("format") != "ai-duo-chat-postgres-data-snapshot-v1":
        raise ValueError("Snapshot format is not recognized.")
    if not isinstance(document.get("source_database"), str) or not document["source_database"]:
        raise ValueError("Snapshot source database is missing.")
    tables = document.get("tables")
    if not isinstance(tables, dict) or set(tables) != set(TABLES):
        raise ValueError("Snapshot table set is incomplete.")
    for table in TABLES:
        if not isinstance(tables[table], list):
            raise ValueError(f"Invalid data for {table}.")
        for row in tables[table]:
            if not isinstance(row, dict) or set(row) != set(COLUMNS[table]):
                raise ValueError(f"Unexpected columns in {table}; refusing backup.")


def build_snapshot_document(source_database: str, exported_at_utc: str, tables: dict) -> dict:
    """Validate and assemble the exact schema expected by the restore utility."""
    if not isinstance(source_database, str) or not source_database:
        raise ValueError("Source database name is required.")
    if not isinstance(exported_at_utc, str) or not exported_at_utc.endswith("Z"):
        raise ValueError("Export timestamp must be UTC RFC3339 text ending in Z.")
    if not isinstance(tables, dict) or set(tables) != set(TABLES):
        raise ValueError("The export must contain exactly the five usage tables.")

    for table in TABLES:
        if not isinstance(tables[table], list):
            raise ValueError(f"Invalid rows for {table}.")
        for row in tables[table]:
            if not isinstance(row, dict) or set(row) != set(COLUMNS[table]):
                raise ValueError(f"Unexpected columns in {table}.")
            if "user_hash" in row and (
                not isinstance(row["user_hash"], str)
                or not IDENTITY_HASH.fullmatch(row["user_hash"])
            ):
                raise ValueError(f"Invalid pseudonymous identity hash in {table}.")

    document = {
        "format": "ai-duo-chat-postgres-data-snapshot-v1",
        "source_database": source_database,
        "exported_at_utc": exported_at_utc,
        "tables": tables,
    }
    validate_snapshot(document)
    return document


def encrypt_snapshot(document: dict, passphrase: str) -> bytes:
    """Encrypt a validated snapshot using the restore tool's authenticated format."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    import secrets

    validate_snapshot(document)
    if not isinstance(passphrase, str) or len(passphrase) < 16:
        raise ValueError("Use a backup passphrase of at least 16 characters.")
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(12)
    key = Scrypt(salt=salt, length=32, n=2**14, r=8, p=1).derive(
        passphrase.encode("utf-8")
    )
    plaintext = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, AAD)
    return MAGIC + salt + nonce + ciphertext


def decrypt_snapshot_bytes(blob: bytes, passphrase: str) -> dict:
    """Test helper for the same authenticated snapshot format used by restore."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    if len(blob) < 6 + 16 + 12 + 16 or blob[:6] != MAGIC:
        raise ValueError("Unsupported or damaged backup file.")
    salt, nonce, ciphertext = blob[6:22], blob[22:34], blob[34:]
    key = Scrypt(salt=salt, length=32, n=2**14, r=8, p=1).derive(
        passphrase.encode("utf-8")
    )
    document = json.loads(AESGCM(key).decrypt(nonce, ciphertext, AAD))
    validate_snapshot(document)
    return document


def capture_snapshot(connection) -> dict:
    """Read all usage tables under one repeatable-read, read-only transaction."""
    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    cursor = connection.cursor()
    cursor.execute(
        "SELECT current_database(), "
        "to_char(timezone('utc', now()), 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')"
    )
    source_database, exported_at_utc = cursor.fetchone()

    tables = {}
    for table in TABLES:
        columns = COLUMNS[table]
        column_sql = ", ".join(f'"{column}"' for column in columns)
        order_column = columns[0]
        cursor.execute(
            f'SELECT {column_sql} FROM "{table}" ORDER BY "{order_column}"'
        )
        names = [item.name for item in cursor.description]
        tables[table] = [dict(zip(names, row)) for row in cursor.fetchall()]

    document = build_snapshot_document(source_database, exported_at_utc, tables)
    connection.commit()
    return document


def write_exclusive(path: Path, blob: bytes) -> None:
    """Create a new mode-0600 file; never overwrite an existing backup."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        try:
            path.unlink(missing_ok=True)
        finally:
            raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, help="New encrypted backup file (must not exist)"
    )
    args = parser.parse_args()

    database_url = os.environ.get("AI_DUO_BACKUP_DATABASE_URL", "").strip()
    if not database_url:
        print(
            "Set AI_DUO_BACKUP_DATABASE_URL securely in the operator environment.",
            file=sys.stderr,
        )
        return 2

    passphrase = getpass.getpass("New backup passphrase (minimum 16 characters): ")
    confirmation = getpass.getpass("Confirm backup passphrase: ")
    if passphrase != confirmation or len(passphrase) < 16:
        print("Passphrases did not match or were too short.", file=sys.stderr)
        return 2

    try:
        import psycopg

        with psycopg.connect(database_url, connect_timeout=10) as connection:
            document = capture_snapshot(connection)
        blob = encrypt_snapshot(document, passphrase)
        timestamp = document["exported_at_utc"].replace(":", "").replace("-", "")
        output = args.output or Path(f"ai-duo-chat-usage-{timestamp}.aes")
        write_exclusive(output, blob)
        digest = hashlib.sha256(blob).hexdigest()
        checksum_path = Path(str(output) + ".sha256")
        try:
            write_exclusive(
                checksum_path, f"{digest}  {output.name}\n".encode("ascii")
            )
        except Exception:
            output.unlink(missing_ok=True)
            raise
        counts = {table: len(document["tables"][table]) for table in TABLES}
        print("Encrypted application-data snapshot created.")
        print("Source database:", document["source_database"])
        print("Exported at UTC:", document["exported_at_utc"])
        print("Backup file:", output)
        print("SHA-256:", digest)
        print("Table row counts:", json.dumps(counts, sort_keys=True))
        print("Keep the passphrase separately. Store this file outside Git and the app service.")
        return 0
    except Exception as exc:
        print(
            f"Backup failed safely ({type(exc).__name__}); connection details and row data were withheld.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
