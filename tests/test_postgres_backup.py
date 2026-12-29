import pytest

from create_postgres_snapshot import (
    build_snapshot_document,
    decrypt_snapshot_bytes,
    encrypt_snapshot,
)


def _doc():
    user_hash = "a" * 64
    return build_snapshot_document(
        "ai_duo_chat_release_gate3_db",
        "2026-12-29T15:52:33Z",
        {
            "usage_users": [{"user_hash": user_hash, "created_at": 1, "last_seen_at": 2}],
            "usage_user_blocks": [],
            "usage_events": [
                {
                    "event_id": 1,
                    "user_hash": user_hash,
                    "event_type": "chat_turn",
                    "provider": None,
                    "created_at": 2,
                    "utc_day": 1,
                }
            ],
            "usage_denials": [],
            "usage_meta": [{"meta_key": "last_seen_epoch", "meta_value": 2}],
        },
    )


def test_encrypted_snapshot_round_trip_matches_restore_format():
    doc = _doc()
    blob = encrypt_snapshot(doc, "correct horse battery staple 2026")
    assert blob.startswith(b"AIDUO1")
    assert decrypt_snapshot_bytes(blob, "correct horse battery staple 2026") == doc


def test_encryption_authentication_rejects_wrong_passphrase():
    blob = encrypt_snapshot(_doc(), "correct horse battery staple 2026")
    with pytest.raises(Exception):
        decrypt_snapshot_bytes(blob, "wrong passphrase 2026")


def test_snapshot_rejects_malformed_identity_hash():
    doc = _doc()
    doc["tables"]["usage_users"][0]["user_hash"] = "not-a-hash"
    with pytest.raises(ValueError, match="identity hash"):
        build_snapshot_document(
            doc["source_database"], doc["exported_at_utc"], doc["tables"]
        )


def test_snapshot_requires_exact_table_set():
    doc = _doc()
    tables = dict(doc["tables"])
    tables.pop("usage_meta")
    with pytest.raises(ValueError, match="exactly the five"):
        build_snapshot_document(doc["source_database"], doc["exported_at_utc"], tables)
