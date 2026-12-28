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
    client = SimpleNamespace(
        responses=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(
                output_text="  OpenAI answer  "
            )
        )
    )
    assert request_openai(client, "model", "question") == "OpenAI answer"


def test_request_gemini():
    client = SimpleNamespace(
        interactions=SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(
                output_text="  Gemini answer  "
            )
        )
    )
    assert request_gemini(client, "model", "question") == "Gemini answer"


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
