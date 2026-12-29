from types import SimpleNamespace

from duo_core import (
    EMPTY_RESPONSE,
    InMemoryUsageGuard,
    PerUserUsageGuard,
    build_previous_context,
    combined_assessment,
    is_authorized_identity,
    provider_result_status,
    request_gemini,
    request_openai,
    reserve_provider_call_safely,
    SQLiteUsageGuard,
    MAX_PROVIDER_OUTPUT_TOKENS,
    MAX_COMBINED_OUTPUT_TOKENS,
)


def test_build_previous_context():
    history = [
        {"question": "Hello", "openai": "Hi", "gemini": "Hello"}
    ]
    result = build_previous_context(history)
    assert "Hello" in result
    assert "ChatGPT: Hi" in result


def test_build_previous_context_limits_history():
    history = [
        {"question": str(i), "openai": "", "gemini": ""}
        for i in range(10)
    ]
    result = build_previous_context(history, max_items=3)
    assert "User: 7" in result
    assert "User: 9" in result
    assert "User: 6" not in result


def test_build_previous_context_rejects_invalid_input():
    assert build_previous_context(None) == ""


def test_authorized_identity():
    assert is_authorized_identity(
        "user@example.com",
        True,
        2000,
        ["user@example.com"],
        now=1000,
    )


def test_unauthorized_identity():
    assert not is_authorized_identity(
        "user@example.com",
        False,
        2000,
        ["user@example.com"],
        now=1000,
    )


def test_expired_identity():
    assert not is_authorized_identity(
        "user@example.com",
        True,
        900,
        ["user@example.com"],
        now=1000,
    )


def test_provider_result_status():
    assert provider_result_status(
        "OpenAI", "A valid answer"
    ) == "Completed"

    assert provider_result_status(
        "Gemini", EMPTY_RESPONSE
    ) == "Failed"

    assert provider_result_status(
        "Gemini", "Gemini API key is missing."
    ) == "Not configured"


def test_request_openai():
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(output_text="  OpenAI answer  ")

    client = SimpleNamespace(responses=SimpleNamespace(create=create))
    assert request_openai(client, "model", "question") == "OpenAI answer"
    assert calls[0]["max_output_tokens"] == MAX_PROVIDER_OUTPUT_TOKENS


def test_request_gemini():
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(output_text="  Gemini answer  ")

    client = SimpleNamespace(interactions=SimpleNamespace(create=create))
    assert request_gemini(client, "model", "question") == "Gemini answer"
    assert calls[0]["generation_config"]["max_output_tokens"] == MAX_PROVIDER_OUTPUT_TOKENS


def test_missing_provider_clients():
    from duo_core import OPENAI_MISSING, GEMINI_MISSING

    assert request_openai(None, "model", "question") == OPENAI_MISSING
    assert request_gemini(None, "model", "question") == GEMINI_MISSING


def test_usage_guard_limits():
    clock = [1000]
    guard = InMemoryUsageGuard(
        max_turns_per_minute=2,
        max_turns_per_day=5,
        clock=lambda: clock[0],
    )

    assert guard.reserve_chat_turn()[0]
    assert guard.reserve_chat_turn()[0]
    assert not guard.reserve_chat_turn()[0]

    clock[0] += 61
    assert guard.reserve_chat_turn()[0]


def test_per_user_usage_guard():
    guard = PerUserUsageGuard(
        max_users=2,
        max_turns_per_minute=5,
        max_turns_per_day=10,
        clock=lambda: 1000,
    )

    # Email matching is case-insensitive and reuses the same user guard.
    assert guard.reserve("user@example.com")[0]
    assert guard.reserve("USER@example.com")[0]

    # A second distinct user is allowed; a third exceeds max_users=2.
    assert guard.reserve("another@example.com")[0]
    assert not guard.reserve("third@example.com")[0]


def test_combined_assessment_without_client():
    result = combined_assessment(
        None, "model", "question", "answer 1", "answer 2"
    )
    assert "skipped" in result.lower()


def test_combined_assessment_rejects_unusable_answers():
    result = combined_assessment(
        None, "model", "question", EMPTY_RESPONSE, "answer"
    )
    assert "skipped" in result.lower()



def test_authorized_identity_normalizes_email_case_and_whitespace():
    assert is_authorized_identity(
        "  User@Example.com ",
        True,
        2000,
        ["user@example.com"],
        now=1000,
    )


def test_authorized_identity_rejects_missing_or_invalid_claims():
    invalid_claims = [
        ("user@example.com", False, 2000, ["user@example.com"]),
        ("user@example.com", True, None, ["user@example.com"]),
        ("user@example.com", True, True, ["user@example.com"]),
        ("", True, 2000, ["user@example.com"]),
        ("user@example.com", True, 2000, None),
        ("user@example.com", True, 2000, []),
    ]
    for email, verified, expiry, allowlist in invalid_claims:
        assert not is_authorized_identity(
            email, verified, expiry, allowlist, now=1000
        )


def test_provider_result_status_marks_timeouts_as_timed_out():
    assert provider_result_status(
        "OpenAI", "ChatGPT request timed out after 75 seconds."
    ) == "Timed out"
    assert provider_result_status(
        "Gemini", "Gemini request timed out after one API attempt."
    ) == "Timed out"


def test_combined_assessment_skips_timeouts_and_provider_failures():
    rejected_answers = [
        (
            "ChatGPT request timed out after 75 seconds.",
            "A valid Gemini answer",
        ),
        (
            "A valid OpenAI answer",
            "Gemini request timed out after one API attempt.",
        ),
        (
            "OpenAI request failed: connection error.",
            "A valid Gemini answer",
        ),
        (
            "A valid OpenAI answer",
            "Gemini quota or rate limit reached (HTTP 429).",
        ),
        (
            "A valid OpenAI answer",
            "Gemini API key is missing.",
        ),
        (
            EMPTY_RESPONSE,
            "A valid Gemini answer",
        ),
    ]

    for answer_openai, answer_gemini in rejected_answers:
        calls = []

        def create(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(output_text="Should not be called")

        client = SimpleNamespace(
            responses=SimpleNamespace(create=create)
        )
        result = combined_assessment(
            client, "model", "question", answer_openai, answer_gemini
        )

        assert "skipped" in result.lower()
        assert calls == []


def test_combined_assessment_calls_openai_once_for_two_completed_answers():
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(output_text="  Balanced summary  ")

    client = SimpleNamespace(responses=SimpleNamespace(create=create))
    result = combined_assessment(
        client,
        "model",
        "Original question",
        "Completed OpenAI answer",
        "Completed Gemini answer",
    )

    assert result == "Balanced summary"
    assert len(calls) == 1
    assert "Original question" in calls[0]["input"]
    assert "Completed OpenAI answer" in calls[0]["input"]
    assert "Completed Gemini answer" in calls[0]["input"]
    assert calls[0]["max_output_tokens"] == MAX_COMBINED_OUTPUT_TOKENS


def test_usage_guard_does_not_reopen_minute_window_after_clock_rollback():
    clock = [1000]
    guard = InMemoryUsageGuard(
        max_turns_per_minute=1,
        max_turns_per_day=3,
        clock=lambda: clock[0],
    )

    assert guard.reserve_chat_turn()[0]
    clock[0] = 900
    assert not guard.reserve_chat_turn()[0]
    clock[0] = 1060
    assert guard.reserve_chat_turn()[0]


def test_usage_guard_resets_daily_limit_at_utc_day_boundary():
    clock = [86399]
    guard = InMemoryUsageGuard(
        max_turns_per_minute=5,
        max_turns_per_day=1,
        clock=lambda: clock[0],
    )

    assert guard.reserve_chat_turn()[0]
    assert not guard.reserve_chat_turn()[0]
    clock[0] = 86400
    assert guard.reserve_chat_turn()[0]


def test_usage_guard_rejects_non_positive_limits():
    for kwargs in (
        {"max_turns_per_minute": 0, "max_turns_per_day": 1},
        {"max_turns_per_minute": 1, "max_turns_per_day": 0},
    ):
        try:
            InMemoryUsageGuard(**kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError("Expected invalid usage limits to be rejected")


def test_per_user_guard_rejects_blank_identity():
    guard = PerUserUsageGuard(clock=lambda: 1000)
    assert not guard.reserve("")[0]
    assert not guard.reserve("   ")[0]
    assert not guard.reserve(None)[0]
    assert guard._guards == {}


def test_sqlite_usage_guard_persists_chat_turn_limit_across_instances(tmp_path):
    database = tmp_path / "usage.sqlite3"
    settings = {
        "identity_secret": "test-identity-secret-that-is-at-least-32-chars",
        "user_turns_per_minute": 5,
        "user_turns_per_day": 1,
        "global_turns_per_minute": 10,
        "global_turns_per_day": 10,
        "clock": lambda: 1000,
    }

    first_instance = SQLiteUsageGuard(database, **settings)
    assert first_instance.reserve_chat_turn("alice@example.com")[0]

    # A new object simulates a process restart; the limit remains enforced.
    second_instance = SQLiteUsageGuard(database, **settings)
    allowed, message = second_instance.reserve_chat_turn("alice@example.com")
    assert not allowed
    assert "daily limit" in message.lower()


def test_sqlite_usage_guard_persists_provider_call_limits(tmp_path):
    database = tmp_path / "usage.sqlite3"
    settings = {
        "identity_secret": "test-identity-secret-that-is-at-least-32-chars",
        "provider_limits": {
            "openai": (1, 1, 1, 1),
            "gemini": (1, 1, 1, 1),
        },
        "clock": lambda: 1000,
    }

    first_instance = SQLiteUsageGuard(database, **settings)
    assert first_instance.reserve_chat_turn("alice@example.com")[0]
    assert first_instance.reserve_provider_call("alice@example.com", "openai")[0]
    assert first_instance.reserve_provider_call("alice@example.com", "gemini")[0]

    second_instance = SQLiteUsageGuard(database, **settings)
    assert not second_instance.reserve_provider_call(
        "alice@example.com", "openai"
    )[0]
    assert not second_instance.reserve_provider_call(
        "alice@example.com", "gemini"
    )[0]


def test_sqlite_usage_guard_persists_user_cap_and_hides_raw_email(tmp_path):
    database = tmp_path / "usage.sqlite3"
    settings = {
        "identity_secret": "test-identity-secret-that-is-at-least-32-chars",
        "max_users": 1,
        "clock": lambda: 1000,
    }

    guard = SQLiteUsageGuard(database, **settings)
    assert guard.reserve_chat_turn("alice@example.com")[0]
    allowed, message = guard.reserve_chat_turn("bob@example.com")
    assert not allowed
    assert "user limit" in message.lower()

    raw_database = database.read_bytes()
    assert b"alice@example.com" not in raw_database
    assert b"bob@example.com" not in raw_database


def test_sqlite_usage_guard_enforces_limits_under_concurrency(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    database = tmp_path / "usage.sqlite3"
    guard = SQLiteUsageGuard(
        database,
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        user_turns_per_minute=3,
        user_turns_per_day=3,
        global_turns_per_minute=3,
        global_turns_per_day=3,
        clock=lambda: 1000,
    )

    with ThreadPoolExecutor(max_workers=10) as executor:
        results = list(
            executor.map(
                lambda _: guard.reserve_chat_turn("alice@example.com")[0],
                range(10),
            )
        )

    assert sum(results) == 3


def test_sqlite_usage_guard_uses_utc_day_reset(tmp_path):
    database = tmp_path / "usage.sqlite3"
    clock = [86399]
    guard = SQLiteUsageGuard(
        database,
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        user_turns_per_minute=5,
        user_turns_per_day=1,
        global_turns_per_minute=10,
        global_turns_per_day=5,
        clock=lambda: clock[0],
    )

    assert guard.reserve_chat_turn("alice@example.com")[0]
    assert not guard.reserve_chat_turn("alice@example.com")[0]
    clock[0] = 86400
    assert guard.reserve_chat_turn("alice@example.com")[0]


def test_sqlite_usage_guard_rejects_weak_secret_and_bad_limits(tmp_path):
    import pytest

    with pytest.raises(ValueError):
        SQLiteUsageGuard(
            tmp_path / "usage.sqlite3",
            identity_secret="too-short",
        )

    with pytest.raises(ValueError):
        SQLiteUsageGuard(
            tmp_path / "other.sqlite3",
            identity_secret="test-identity-secret-that-is-at-least-32-chars",
            max_users=0,
        )


def test_sqlite_usage_guard_rejects_provider_calls_without_turn(tmp_path):
    guard = SQLiteUsageGuard(
        tmp_path / "usage.sqlite3",
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        clock=lambda: 1000,
    )
    allowed, message = guard.reserve_provider_call(
        "alice@example.com", "openai"
    )
    assert not allowed
    assert "reserve a chat turn" in message.lower()


def test_sqlite_usage_guard_rejects_unknown_provider(tmp_path):
    guard = SQLiteUsageGuard(
        tmp_path / "usage.sqlite3",
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        clock=lambda: 1000,
    )
    assert guard.reserve_chat_turn("alice@example.com")[0]
    allowed, message = guard.reserve_provider_call(
        "alice@example.com", "unknown"
    )
    assert not allowed
    assert "unsupported" in message.lower()


def test_request_openai_rejects_incomplete_capped_response():
    client = SimpleNamespace(
        responses=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(
                status="incomplete",
                output_text="A partial answer that must not be treated as complete.",
            )
        )
    )
    result = request_openai(client, "model", "question")
    assert "response incomplete" in result.lower()
    assert provider_result_status("OpenAI", result) == "Failed"


def test_request_gemini_rejects_incomplete_capped_response():
    client = SimpleNamespace(
        interactions=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(
                status="incomplete",
                output_text="A partial answer that must not be treated as complete.",
            )
        )
    )
    result = request_gemini(client, "model", "question")
    assert "response incomplete" in result.lower()
    assert provider_result_status("Gemini", result) == "Failed"


def test_combined_assessment_skips_incomplete_response_status():
    client_calls = []

    def create(**kwargs):
        client_calls.append(kwargs)
        return SimpleNamespace(status="completed", output_text="Not expected")

    client = SimpleNamespace(responses=SimpleNamespace(create=create))
    result = combined_assessment(
        client,
        "model",
        "Question",
        "OpenAI response incomplete (status: incomplete).",
        "A completed Gemini answer",
    )
    assert "skipped" in result.lower()
    assert client_calls == []


def test_reserve_provider_call_safely_preserves_success_and_denial():
    class AllowedGuard:
        def reserve_provider_call(self, email, provider):
            return True, ""

    class DeniedGuard:
        def reserve_provider_call(self, email, provider):
            return False, "Daily provider limit reached."

    assert reserve_provider_call_safely(
        AllowedGuard(), "alice@example.com", "openai"
    ) == (True, "")
    assert reserve_provider_call_safely(
        DeniedGuard(), "alice@example.com", "gemini"
    ) == (False, "Daily provider limit reached.")


def test_reserve_provider_call_safely_fails_closed_on_storage_error():
    class BrokenGuard:
        def reserve_provider_call(self, email, provider):
            raise OSError("database unavailable")

    allowed, message = reserve_provider_call_safely(
        BrokenGuard(), "alice@example.com", "openai"
    )
    assert not allowed
    assert "no provider request was sent" in message.lower()
    assert "database unavailable" not in message.lower()


def test_sqlite_usage_guard_deletes_user_data_transactionally(tmp_path):
    import sqlite3

    database = tmp_path / "usage.sqlite3"
    guard = SQLiteUsageGuard(
        database,
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        clock=lambda: 1000,
    )
    assert guard.reserve_chat_turn("alice@example.com")[0]
    assert guard.reserve_provider_call("alice@example.com", "openai")[0]
    assert guard.reserve_chat_turn("bob@example.com")[0]

    deleted_events = guard.delete_user_data("alice@example.com")

    assert deleted_events == 2
    with sqlite3.connect(database) as connection:
        alice_hash = guard._user_hash("alice@example.com")
        bob_hash = guard._user_hash("bob@example.com")
        assert connection.execute(
            "SELECT COUNT(*) FROM usage_events WHERE user_hash = ?",
            (alice_hash,),
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM usage_users WHERE user_hash = ?",
            (alice_hash,),
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM usage_users WHERE user_hash = ?",
            (bob_hash,),
        ).fetchone()[0] == 1

    # Deletion removes that user's counters so a fresh session can start cleanly.
    assert guard.reserve_chat_turn("alice@example.com")[0]


def test_sqlite_usage_guard_delete_user_data_is_safe_for_blank_identity(tmp_path):
    guard = SQLiteUsageGuard(
        tmp_path / "usage.sqlite3",
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        clock=lambda: 1000,
    )
    assert guard.delete_user_data("") == 0
    assert guard.delete_user_data(None) == 0


def test_delete_user_data_and_clear_session_clears_keys_and_history():
    from duo_core import delete_user_data_and_clear_session

    class Guard:
        def __init__(self):
            self.deleted = []

        def delete_user_data(self, email):
            self.deleted.append(email)

    guard = Guard()
    state = {
        "openai_api_key_input": "openai-secret",
        "gemini_api_key_input": "gemini-secret",
        "history": [{"question": "private"}],
        "identity_email": "alice@example.com",
        "keep": "unrelated",
    }

    assert delete_user_data_and_clear_session(guard, "alice@example.com", state)
    assert guard.deleted == ["alice@example.com"]
    assert "openai_api_key_input" not in state
    assert "gemini_api_key_input" not in state
    assert "history" not in state
    # Keep identity stable through the callback rerun so the completion flag
    # is not erased by the app's account-switch cleanup.
    assert state["identity_email"] == "alice@example.com"
    assert state["keep"] == "unrelated"


def test_delete_user_data_failure_clears_keys_without_claiming_success():
    from duo_core import delete_user_data_and_clear_session

    class BrokenGuard:
        def delete_user_data(self, email):
            raise OSError("database unavailable")

    state = {
        "openai_api_key_input": "openai-secret",
        "gemini_api_key_input": "gemini-secret",
        "history": [{"question": "retained until deletion succeeds"}],
        "identity_email": "alice@example.com",
    }

    assert not delete_user_data_and_clear_session(
        BrokenGuard(), "alice@example.com", state
    )
    assert "openai_api_key_input" not in state
    assert "gemini_api_key_input" not in state
    assert state["history"] == [{"question": "retained until deletion succeeds"}]
    assert state["identity_email"] == "alice@example.com"


def test_access_mode_defaults_to_invite_only_and_rejects_unknown_values():
    import pytest
    from duo_core import parse_access_mode

    assert parse_access_mode(None) == "invite_only"
    assert parse_access_mode("  ") == "invite_only"
    assert parse_access_mode("PUBLIC") == "public"
    assert parse_access_mode("invite_only") == "invite_only"
    with pytest.raises(ValueError):
        parse_access_mode("open-to-everyone")


def test_normalize_email_list_handles_strings_and_lists():
    from duo_core import normalize_email_list

    assert normalize_email_list(" Alice@example.com,BOB@example.com,alice@example.com ") == [
        "alice@example.com",
        "bob@example.com",
    ]
    assert normalize_email_list([" Alice@example.com ", None, ""]) == ["alice@example.com"]
    assert normalize_email_list(None) == []


def test_public_access_requires_verified_and_unexpired_identity_without_allowlist():
    from duo_core import is_authorized_identity

    assert is_authorized_identity(
        "public-user@example.com", True, 2000, [], now=1000, access_mode="public"
    )
    assert not is_authorized_identity(
        "public-user@example.com", False, 2000, [], now=1000, access_mode="public"
    )
    assert not is_authorized_identity(
        "public-user@example.com", True, 900, [], now=1000, access_mode="public"
    )
    assert not is_authorized_identity(
        "public-user@example.com", True, 2000, [], now=1000, access_mode="invalid"
    )


def test_admin_identity_requires_separate_allowlist():
    from duo_core import is_admin_identity

    assert is_admin_identity("admin@example.com", True, 2000, ["admin@example.com"], now=1000)
    assert not is_admin_identity("ordinary@example.com", True, 2000, ["admin@example.com"], now=1000)


def test_sqlite_usage_guard_records_denials_and_returns_pseudonymous_admin_snapshot(tmp_path):
    database = tmp_path / "usage.sqlite3"
    guard = SQLiteUsageGuard(
        database,
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        user_turns_per_day=1,
        global_turns_per_day=10,
        clock=lambda: 1000,
    )

    assert guard.reserve_chat_turn("alice@example.com")[0]
    allowed, message = guard.reserve_chat_turn("alice@example.com")
    assert not allowed
    assert "daily limit" in message.lower()
    assert guard.reserve_chat_turn("bob@example.com")[0]

    snapshot = guard.admin_usage_snapshot(hours=24, top_n=10)
    assert snapshot["chat_turns"] == 2
    assert snapshot["active_users"] == 2
    assert snapshot["denied_attempts"] == 1
    assert snapshot["denial_reasons"] == [{"reason": "user_daily_limit", "count": 1}]
    assert len(snapshot["top_users"]) == 2
    alice_hash = guard._user_hash("alice@example.com")[:10]
    alice_row = next(row for row in snapshot["top_users"] if row["user_id"] == alice_hash)
    assert alice_row["accepted_requests"] == 1
    assert alice_row["denied_attempts"] == 1
    assert "alice@example.com" not in repr(snapshot)
    assert "bob@example.com" not in repr(snapshot)


def test_sqlite_usage_guard_deletes_denial_events_with_user_data(tmp_path):
    import sqlite3

    database = tmp_path / "usage.sqlite3"
    guard = SQLiteUsageGuard(
        database,
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        user_turns_per_day=1,
        clock=lambda: 1000,
    )
    assert guard.reserve_chat_turn("alice@example.com")[0]
    assert not guard.reserve_chat_turn("alice@example.com")[0]
    assert guard.set_user_suspended("alice@example.com", True)

    deleted = guard.delete_user_data("alice@example.com")
    assert deleted == 3  # one accepted reservation, one denial and one suspension

    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM usage_denials").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM usage_user_blocks").fetchone()[0] == 0


def test_sqlite_admin_snapshot_rejects_invalid_windows(tmp_path):
    import pytest

    guard = SQLiteUsageGuard(
        tmp_path / "usage.sqlite3",
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        clock=lambda: 1000,
    )
    with pytest.raises(ValueError):
        guard.admin_usage_snapshot(hours=0)
    with pytest.raises(ValueError):
        guard.admin_usage_snapshot(hours=24, top_n=0)


def test_sqlite_usage_guard_aggregates_repeated_denials_per_user_per_minute(tmp_path):
    import sqlite3

    database = tmp_path / "usage.sqlite3"
    guard = SQLiteUsageGuard(
        database,
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        user_turns_per_day=1,
        clock=lambda: 1000,
    )
    assert guard.reserve_chat_turn("alice@example.com")[0]
    for _ in range(4):
        assert not guard.reserve_chat_turn("alice@example.com")[0]

    snapshot = guard.admin_usage_snapshot()
    assert snapshot["denied_attempts"] == 4
    assert snapshot["denial_reasons"] == [{"reason": "user_daily_limit", "count": 4}]
    with sqlite3.connect(database) as connection:
        rows = connection.execute("SELECT COUNT(*) FROM usage_denials").fetchone()[0]
        assert rows == 1
        attempts = connection.execute("SELECT attempt_count FROM usage_denials").fetchone()[0]
        assert attempts == 4


def test_admin_snapshot_purges_expired_events_using_monotonic_clock(tmp_path):
    clock = [1000]
    guard = SQLiteUsageGuard(
        tmp_path / "usage.sqlite3",
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        user_turns_per_day=1,
        clock=lambda: clock[0],
    )
    assert guard.reserve_chat_turn("alice@example.com")[0]
    assert not guard.reserve_chat_turn("alice@example.com")[0]
    clock[0] = 1000 + 49 * 3600
    snapshot = guard.admin_usage_snapshot(hours=24)
    assert snapshot["chat_turns"] == 0
    assert snapshot["denied_attempts"] == 0


def test_validate_access_configuration_requires_admins_in_every_mode():
    import pytest
    from duo_core import validate_access_configuration

    with pytest.raises(ValueError, match="ADMIN_EMAILS"):
        validate_access_configuration("invite_only", ["user@example.com"], [])
    with pytest.raises(ValueError, match="ADMIN_EMAILS"):
        validate_access_configuration("public", [], [])


def test_validate_access_configuration_invite_only_requires_allowlist():
    import pytest
    from duo_core import validate_access_configuration

    with pytest.raises(ValueError, match="ALLOWED_EMAILS"):
        validate_access_configuration("invite_only", [], ["admin@example.com"])


def test_validate_access_configuration_public_mode_allows_empty_invite_list():
    from duo_core import validate_access_configuration

    mode, allowed, admins = validate_access_configuration(
        "public", [], [" Admin@example.com "]
    )
    assert mode == "public"
    assert allowed == []
    assert admins == ["admin@example.com"]


def test_validate_access_configuration_enforces_list_size_limits():
    import pytest
    from duo_core import validate_access_configuration

    many_users = [f"user{i}@example.com" for i in range(51)]
    many_admins = [f"admin{i}@example.com" for i in range(11)]
    with pytest.raises(ValueError, match="ALLOWED_EMAILS"):
        validate_access_configuration("invite_only", many_users, ["admin@example.com"])
    with pytest.raises(ValueError, match="ADMIN_EMAILS"):
        validate_access_configuration("public", [], many_admins)


def test_usage_denial_schema_migrates_existing_database(tmp_path):
    import sqlite3

    database = tmp_path / "usage.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE usage_denials (
                denial_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_hash TEXT NOT NULL,
                event_type TEXT NOT NULL,
                provider TEXT,
                denial_code TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )

    guard = SQLiteUsageGuard(
        database,
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        user_turns_per_day=1,
        clock=lambda: 1000,
    )
    assert guard.reserve_chat_turn("alice@example.com")[0]
    assert not guard.reserve_chat_turn("alice@example.com")[0]
    snapshot = guard.admin_usage_snapshot()
    assert snapshot["denied_attempts"] == 1

    with sqlite3.connect(database) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(usage_denials)")
        }
        assert "attempt_count" in columns


def test_public_preview_capacity_denial_is_visible_to_admin(tmp_path):
    guard = SQLiteUsageGuard(
        tmp_path / "usage.sqlite3",
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        max_users=1,
        clock=lambda: 1000,
    )
    assert guard.reserve_chat_turn("first-user@example.com")[0]
    allowed, message = guard.reserve_chat_turn("second-user@example.com")
    assert not allowed
    assert "active-user limit" in message.lower()

    snapshot = guard.admin_usage_snapshot()
    assert snapshot["registered_users_30d"] == 1
    assert snapshot["denied_attempts"] == 1
    assert snapshot["denial_reasons"] == [
        {"reason": "active_user_capacity", "count": 1}
    ]

def test_sqlite_usage_guard_admin_can_suspend_and_restore_hmac_identity(tmp_path):
    guard = SQLiteUsageGuard(
        tmp_path / "usage.sqlite3",
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        clock=lambda: 1000,
    )
    email = "suspended-user@example.com"

    assert not guard.is_user_suspended(email)
    assert guard.set_user_suspended(email, True)
    assert guard.is_user_suspended(email)
    allowed, message = guard.reserve_chat_turn(email)
    assert not allowed
    assert "suspended" in message.lower()

    snapshot = guard.admin_usage_snapshot()
    assert snapshot["denial_reasons"] == [
        {"reason": "account_suspended", "count": 1}
    ]
    assert email not in repr(snapshot)

    assert not guard.set_user_suspended(email, False)
    assert not guard.is_user_suspended(email)
    assert guard.reserve_chat_turn(email)[0]


def test_sqlite_usage_guard_rejects_invalid_suspension_arguments(tmp_path):
    import pytest

    guard = SQLiteUsageGuard(
        tmp_path / "usage.sqlite3",
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        clock=lambda: 1000,
    )
    with pytest.raises(ValueError, match="boolean"):
        guard.set_user_suspended("alice@example.com", "yes")
    with pytest.raises(ValueError, match="identity"):
        guard.set_user_suspended("", True)

def test_admin_snapshot_purges_inactive_profiles_but_retains_suspension_markers(tmp_path):
    import sqlite3

    clock = [1000]
    database = tmp_path / "usage.sqlite3"
    guard = SQLiteUsageGuard(
        database,
        identity_secret="test-identity-secret-that-is-at-least-32-chars",
        clock=lambda: clock[0],
    )
    email = "inactive-suspended@example.com"

    assert guard.reserve_chat_turn(email)[0]
    assert guard.set_user_suspended(email, True)

    clock[0] += 31 * 86400
    snapshot = guard.admin_usage_snapshot(hours=24, top_n=10)
    assert snapshot["registered_users_30d"] == 0
    assert snapshot["chat_turns"] == 0

    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM usage_users").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0] == 0
        # Suspension is an explicit admin decision, retained until restore/deletion.
        assert connection.execute("SELECT COUNT(*) FROM usage_user_blocks").fetchone()[0] == 1

    assert guard.is_user_suspended(email)
    assert guard.delete_user_data(email) == 1
    assert not guard.is_user_suspended(email)

    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM usage_user_blocks").fetchone()[0] == 0
