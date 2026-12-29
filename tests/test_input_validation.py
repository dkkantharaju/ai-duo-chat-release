import pytest

from duo_core import MAX_CHAT_PROMPT_CHARS, validate_chat_prompt


def test_validate_chat_prompt_trims_and_accepts_normal_text():
    assert validate_chat_prompt("  Explain STA basics  ") == (
        True,
        "Explain STA basics",
        "",
    )


def test_validate_chat_prompt_accepts_multiline_text():
    valid, prompt, error = validate_chat_prompt("First line\nSecond line\twith a tab")
    assert valid
    assert prompt == "First line\nSecond line\twith a tab"
    assert error == ""


@pytest.mark.parametrize("value", [None, 123, [], {}])
def test_validate_chat_prompt_rejects_non_text(value):
    valid, prompt, error = validate_chat_prompt(value)
    assert not valid
    assert prompt == ""
    assert "plain text" in error.lower()


@pytest.mark.parametrize("value", ["", "   ", "\t\n "])
def test_validate_chat_prompt_rejects_blank_input(value):
    valid, prompt, error = validate_chat_prompt(value)
    assert not valid
    assert prompt == ""
    assert "enter a question" in error.lower()


def test_validate_chat_prompt_enforces_character_limit():
    valid, prompt, error = validate_chat_prompt("x" * MAX_CHAT_PROMPT_CHARS)
    assert valid
    assert len(prompt) == MAX_CHAT_PROMPT_CHARS
    assert error == ""

    valid, prompt, error = validate_chat_prompt("x" * (MAX_CHAT_PROMPT_CHARS + 1))
    assert not valid
    assert prompt == ""
    assert "12,000 characters" in error


@pytest.mark.parametrize("control", ["\x00", "\x01", "\x0b", "\x7f", "\x85"])
def test_validate_chat_prompt_rejects_control_characters(control):
    valid, prompt, error = validate_chat_prompt(f"hello{control}world")
    assert not valid
    assert prompt == ""
    assert "control characters" in error.lower()
