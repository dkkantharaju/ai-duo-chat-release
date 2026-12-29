import logging
from types import SimpleNamespace

import pytest

from duo_core import (
    combined_assessment,
    provider_result_status,
    request_gemini,
    request_openai,
)


class FakeProviderError(Exception):
    def __init__(self, status_code, message="synthetic provider error"):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.reason = "synthetic_error"


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (401, "authentication failed"),
        (403, "access denied"),
        (429, "quota or rate limit reached"),
        (500, "service is temporarily unavailable"),
        (503, "service is temporarily unavailable"),
    ],
)
def test_openai_http_failures_are_classified_and_not_retried(status_code, expected):
    calls = []

    def fail(**kwargs):
        calls.append(kwargs)
        raise FakeProviderError(status_code, "synthetic failure")

    client = SimpleNamespace(responses=SimpleNamespace(create=fail))
    result = request_openai(client, "model", "question")

    assert expected in result.lower()
    assert provider_result_status("OpenAI", result) == "Failed"
    assert len(calls) == 1


def test_openai_timeout_is_reported_without_retry():
    calls = []

    def fail(**kwargs):
        calls.append(kwargs)
        raise TimeoutError("synthetic timeout")

    client = SimpleNamespace(responses=SimpleNamespace(create=fail))
    result = request_openai(client, "model", "question")

    assert "timed out" in result.lower()
    assert provider_result_status("OpenAI", result) == "Timed out"
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("status_code", "expected"),
    [
        (401, "authentication failed"),
        (403, "access denied"),
        (429, "quota or rate limit reached"),
        (500, "service is temporarily unavailable"),
        (503, "service is temporarily unavailable"),
    ],
)
def test_gemini_http_failures_are_classified_and_not_retried(status_code, expected):
    calls = []

    def fail(**kwargs):
        calls.append(kwargs)
        raise FakeProviderError(status_code, "synthetic failure")

    client = SimpleNamespace(interactions=SimpleNamespace(create=fail))
    result = request_gemini(client, "model", "question")

    assert expected in result.lower()
    assert provider_result_status("Gemini", result) == "Failed"
    assert len(calls) == 1


def test_gemini_timeout_is_reported_without_retry():
    calls = []

    def fail(**kwargs):
        calls.append(kwargs)
        raise TimeoutError("synthetic timeout")

    client = SimpleNamespace(interactions=SimpleNamespace(create=fail))
    result = request_gemini(client, "model", "question")

    assert "timed out" in result.lower()
    assert provider_result_status("Gemini", result) == "Timed out"
    assert len(calls) == 1


def test_gemini_provider_error_text_is_not_written_to_logs(caplog):
    private_echo = "synthetic-private-prompt-fragment-84721"

    def fail(**kwargs):
        raise FakeProviderError(400, private_echo)

    client = SimpleNamespace(interactions=SimpleNamespace(create=fail))
    with caplog.at_level(logging.WARNING, logger="duo_core"):
        result = request_gemini(client, "model", "question")

    assert private_echo not in caplog.text
    assert private_echo in result


def test_one_provider_can_fail_while_the_other_completes():
    openai_calls = []
    gemini_calls = []

    def fail_openai(**kwargs):
        openai_calls.append(kwargs)
        raise FakeProviderError(401, "invalid test key")

    def succeed_gemini(**kwargs):
        gemini_calls.append(kwargs)
        return SimpleNamespace(output_text="Gemini answer")

    openai_client = SimpleNamespace(responses=SimpleNamespace(create=fail_openai))
    gemini_client = SimpleNamespace(interactions=SimpleNamespace(create=succeed_gemini))

    openai_result = request_openai(openai_client, "model", "question")
    gemini_result = request_gemini(gemini_client, "model", "question")

    assert provider_result_status("OpenAI", openai_result) == "Failed"
    assert provider_result_status("Gemini", gemini_result) == "Completed"
    assert len(openai_calls) == 1
    assert len(gemini_calls) == 1


def test_combined_assessment_provider_failure_is_safely_redacted():
    private_detail = "synthetic-private-provider-detail-92817"

    def fail(**kwargs):
        raise FakeProviderError(429, private_detail)

    client = SimpleNamespace(responses=SimpleNamespace(create=fail))
    result = combined_assessment(
        client,
        "model",
        "question",
        "OpenAI answer",
        "Gemini answer",
    )

    assert result == (
        "Combined assessment failed. Check OpenAI configuration, quota, and network connection."
    )
    assert private_detail not in result
