from deskpilot.redaction import OMITTED, redact


def test_reasoning_count_only_accepts_nonnegative_integer_or_null():
    for value in (0, 12, None):
        assert redact({"reasoning_tokens": value})["reasoning_tokens"] == value
    for value in (True, -1, 1.5, "private", {"text": "private"}):
        assert redact({"reasoning_tokens": value})["reasoning_tokens"] == OMITTED
    assert redact({"reasoning": "private", "reasoning_tokens_extra": 12}) == {
        "reasoning": OMITTED,
        "reasoning_tokens_extra": OMITTED,
    }
