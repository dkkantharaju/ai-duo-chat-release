import logging
from types import SimpleNamespace

from duo_core import _safe_provider_error, request_gemini


def test_provider_error_redacts_common_and_named_credentials():
    google_key = "AIzaSyD" + "x" * 30
    openai_key = "sk-proj-" + "y" * 32
    bearer_token = "synthetic-test-bearer-value-not-a-jwt"  # gitleaks:allow  # Static sanitizer fixture; not a credential.
    custom_key = "custom-provider-secret-123456"
    client_secret = "oauth-client-secret-123456"

    error = SimpleNamespace(
        status_code=401,
        reason=f"api_key={custom_key}",
        message=(
            f"Google key {google_key}; OpenAI key {openai_key}; "
            f"Authorization: Bearer {bearer_token}; "
            f"x-goog-api-key={custom_key}; "
            f'"client_secret":"{client_secret}"'
        ),
    )

    result = _safe_provider_error(error)

    for secret in (google_key, openai_key, bearer_token, custom_key, client_secret):
        assert secret not in result
    assert result.count("[redacted") >= 5


def test_gemini_error_logs_do_not_include_model_identifier_or_credentials(caplog):
    google_key = "AIzaSyD" + "z" * 30
    custom_key = "provider-secret-abcdef123456"

    class FakeProviderError(Exception):
        status_code = 400
        reason = f"key={custom_key}"
        message = f"Request rejected for x-goog-api-key={google_key}"

    def fail(**kwargs):
        raise FakeProviderError("request failed")

    client = SimpleNamespace(interactions=SimpleNamespace(create=fail))
    model = "untrusted-model\nINJECTED-LOG-LINE"

    with caplog.at_level(logging.INFO, logger="duo_core"):
        result = request_gemini(client, model, "test prompt")

    assert "INJECTED-LOG-LINE" not in caplog.text
    assert model not in caplog.text
    assert google_key not in caplog.text
    assert custom_key not in caplog.text
    assert google_key not in result
    assert custom_key not in result
    assert "Gemini request failed after one API attempt" in caplog.text


def test_clear_provider_credentials_removes_keys_but_preserves_other_session_data():
    from duo_core import clear_provider_credentials

    state = {
        "openai_api_key_input": "openai-secret",
        "gemini_api_key_input": "gemini-secret",
        "history": [{"question": "keep this"}],
        "identity_email": "user@example.com",
    }

    clear_provider_credentials(state)

    assert "openai_api_key_input" not in state
    assert "gemini_api_key_input" not in state
    assert state["history"] == [{"question": "keep this"}]
    assert state["identity_email"] == "user@example.com"


def test_clear_provider_credentials_is_safe_for_missing_session_state():
    from duo_core import clear_provider_credentials

    assert clear_provider_credentials(None) is None
    assert clear_provider_credentials(object()) is None
