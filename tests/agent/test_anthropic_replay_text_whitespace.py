"""Regression for #179016: replayed text blocks are trimmed like the stored content, so a resume keeps the prefix.

While a session is live the Anthropic request replays ``anthropic_content_blocks`` verbatim, so a Claude
text block kept its leading/trailing whitespace (``"\\n\\nLet me look at the file."``). The stored
``content`` is trimmed (``_assistant_content_for_storage``) and ``anthropic_content_blocks`` is not
persisted, so after a resume/restart the request rebuilt from the stored content differed at that block
and the prompt cache missed from there on. Replaying the trimmed text makes the first request after a
resume match the last request before it.
"""

import pytest

from agent.anthropic_message_convert import _EMPTY_TEXT_PLACEHOLDER, _convert_assistant_message

TOOL_CALLS = [{"id": "toolu_1", "type": "function", "function": {"name": "look", "arguments": "{\"a\": 1}"}}]
TOOL_USE_BLOCK = {"type": "tool_use", "id": "toolu_1", "name": "look", "input": {"a": 1}}


def _texts(message):
    converted = _convert_assistant_message(message)
    return [b["text"] for b in converted["content"] if isinstance(b, dict) and b.get("type") == "text"]


def _live(block_text):
    return {"role": "assistant", "content": block_text.strip(), "tool_calls": TOOL_CALLS,
            "anthropic_content_blocks": [
                {"type": "thinking", "thinking": "t", "signature": "sig"},
                {"type": "text", "text": block_text},
                TOOL_USE_BLOCK,
            ]}


@pytest.mark.parametrize("text,expected", [
    ("\n\nLet me look at the file.", "Let me look at the file."),
    ("  answer\n", "answer"),
    ("first line\nsecond line", "first line\nsecond line"),
], ids=["leading-blank-lines", "wrapped-spaces", "interior-newline"])
def test_ordered_blocks_replay_trims_the_text_like_storage_does(text, expected):
    assert _texts(_live(text)) == [expected]


def test_the_live_and_resumed_requests_carry_the_same_text_and_tool_blocks():
    block_text = "\n\nLet me look at the file."
    live = _convert_assistant_message(_live(block_text))["content"]
    stored = _convert_assistant_message(
        {"role": "assistant", "content": "Let me look at the file.", "tool_calls": TOOL_CALLS})["content"]

    assert [b["text"] for b in live if b.get("type") == "text"] == \
           [b["text"] for b in stored if b.get("type") == "text"]
    assert [b for b in live if b.get("type") == "tool_use"] == \
           [b for b in stored if b.get("type") == "tool_use"]


def test_a_whitespace_only_replayed_block_is_still_dropped_for_the_placeholder():
    """Trimming never turns a blank block into a real one: it is dropped as before and only the
    placeholder stands in when nothing cacheable survives."""
    msg = {"role": "assistant", "anthropic_content_blocks": [
        {"type": "thinking", "thinking": "t", "signature": "sig"},
        {"type": "text", "text": "  \n"},
    ]}
    assert _texts(msg) == [_EMPTY_TEXT_PLACEHOLDER]
