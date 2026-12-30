import pytest

from duo_core import validate_oidc_configuration


def valid_config(**overrides):
    config = {
        "redirect_uri": "https://chat.example.com/oauth2callback",
        "cookie_secret": "x" * 40,
        "client_id": "google-oauth-client-id",
        "client_secret": "google-oauth-client-secret",
        "server_metadata_url": "https://accounts.google.com/.well-known/openid-configuration",
    }
    config.update(overrides)
    return config


def test_accepts_hosted_https_google_oidc_configuration():
    assert validate_oidc_configuration(valid_config())


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "http://localhost:8501/oauth2callback",
        "http://127.0.0.1:8501/oauth2callback",
        "http://[::1]:8501/oauth2callback",
    ],
)
def test_allows_http_only_for_loopback_development(redirect_uri):
    assert validate_oidc_configuration(valid_config(redirect_uri=redirect_uri))


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "http://chat.example.com/oauth2callback",
        "https://chat.example.com/",
        "https://chat.example.com/oauth2callback/extra",
        "https://chat.example.com/oauth2callback?next=/",
        "https://user:password@chat.example.com/oauth2callback",
    ],
)
def test_rejects_insecure_or_unexpected_redirect_uris(redirect_uri):
    assert not validate_oidc_configuration(valid_config(redirect_uri=redirect_uri))


@pytest.mark.parametrize(
    "overrides",
    [
        {"cookie_secret": "too-short"},
        {"client_id": ""},
        {"client_secret": ""},
        {"server_metadata_url": "http://accounts.google.com/.well-known/openid-configuration"},
        {"server_metadata_url": "https://example.com/.well-known/openid-configuration"},
        {"server_metadata_url": "https://accounts.google.com/other-path"},
    ],
)
def test_rejects_incomplete_or_untrusted_oidc_settings(overrides):
    assert not validate_oidc_configuration(valid_config(**overrides))


@pytest.mark.parametrize("config", [None, [], "not-a-mapping"])
def test_rejects_non_mapping_auth_configuration(config):
    assert not validate_oidc_configuration(config)
