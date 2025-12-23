"""Regression test: TTS should not speak model 'thoughts' / reasoning blocks.

We want the UI to be free to show raw assistant text, but anything sent to the
TTS pipeline should be sanitized so it never reads internal reasoning aloud.
"""

from server.llm.ollama import _clean_tool_artifacts


def test_clean_tool_artifacts_strips_think_blocks():
    raw = "Hello! <think>I should not say this</think> Final answer."
    cleaned = _clean_tool_artifacts(raw)
    assert "I should not say this" not in cleaned
    assert "Hello!" in cleaned
    assert "Final answer." in cleaned


def test_clean_tool_artifacts_strips_reasoning_tokens():
    raw = "Start <|reasoning|>secret plan</|reasoning|> End"
    cleaned = _clean_tool_artifacts(raw)
    assert "secret plan" not in cleaned
    assert "Start" in cleaned
    assert "End" in cleaned
