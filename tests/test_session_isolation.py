from duo_core import clear_user_session_state


def test_identity_change_clears_all_account_scoped_session_data():
    state = {
        "openai_api_key_input": "openai-secret",
        "gemini_api_key_input": "gemini-secret",
        "history": [{"question": "private conversation"}],
        "identity_email": "alice@example.com",
        "admin_account_email": "bob@example.com",
        "confirm_data_deletion": True,
        "data_deletion_complete": True,
        "data_deletion_error": True,
        "unrelated_setting": "preserve",
    }

    clear_user_session_state(state)

    account_fields = (
        "openai_api_key_input",
        "gemini_api_key_input",
        "history",
        "identity_email",
        "admin_account_email",
        "confirm_data_deletion",
        "data_deletion_complete",
        "data_deletion_error",
    )
    assert all(field not in state for field in account_fields)
    assert state == {"unrelated_setting": "preserve"}


def test_identity_change_cleanup_is_safe_for_missing_session_state():
    assert clear_user_session_state(None) is None
    assert clear_user_session_state(object()) is None
