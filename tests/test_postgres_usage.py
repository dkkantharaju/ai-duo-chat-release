"""PostgreSQL integration coverage for shared, multi-instance usage controls."""

import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from postgres_usage import PostgresUsageGuard


@pytest.mark.skipif(
    not os.environ.get("TEST_POSTGRES_URL"),
    reason="TEST_POSTGRES_URL is not configured",
)
def test_postgres_usage_guard_serializes_concurrent_reservations_and_deletes_data():
    guard = PostgresUsageGuard(
        os.environ["TEST_POSTGRES_URL"],
        identity_secret="integration-test-identity-secret-32-bytes-min",
        max_users=50,
        user_turns_per_minute=20,
        user_turns_per_day=5,
        global_turns_per_minute=200,
        global_turns_per_day=500,
    )
    email = f"parallel-{uuid4().hex}@example.test"

    def reserve():
        return guard.reserve_chat_turn(email)[0]

    with ThreadPoolExecutor(max_workers=12) as executor:
        outcomes = list(executor.map(lambda _: reserve(), range(12)))

    assert sum(outcomes) == 5
    snapshot = guard.admin_usage_snapshot(hours=1, top_n=10)
    assert snapshot["chat_turns"] >= 5
    assert snapshot["denied_attempts"] >= 7
    assert any(
        row["reason"] == "user_daily_limit" and row["count"] >= 7
        for row in snapshot["denial_reasons"]
    )
    assert all("@" not in row["user_id"] for row in snapshot["top_users"])

    suspended_email = f"suspended-{uuid4().hex}@example.test"
    assert guard.set_user_suspended(suspended_email, True)
    assert guard.is_user_suspended(suspended_email)
    suspended_allowed, suspended_message = guard.reserve_chat_turn(suspended_email)
    assert not suspended_allowed
    assert "suspended" in suspended_message.lower()
    assert not guard.set_user_suspended(suspended_email, False)
    assert not guard.is_user_suspended(suspended_email)
    assert guard.reserve_chat_turn(suspended_email)[0]
    assert guard.delete_user_data(suspended_email) == 2

    suspended_for_deletion = f"remove-block-{uuid4().hex}@example.test"
    assert guard.set_user_suspended(suspended_for_deletion, True)
    assert guard.delete_user_data(suspended_for_deletion) == 1
    assert not guard.is_user_suspended(suspended_for_deletion)

    deleted = guard.delete_user_data(email)
    assert deleted == 6  # five accepted events plus one aggregated denial row
    after_delete = guard.admin_usage_snapshot(hours=1, top_n=10)
    assert all(
        row["user_id"] != guard._user_hash(email)[:10]
        for row in after_delete["top_users"]
    )


def test_postgres_usage_guard_rejects_non_postgres_url_without_connecting():
    with pytest.raises(ValueError, match="PostgreSQL URL"):
        PostgresUsageGuard(
            "https://example.com/database",
            identity_secret="integration-test-identity-secret-32-bytes-min",
        )
