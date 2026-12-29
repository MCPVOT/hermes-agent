"""Regression for #176956: a cut reason must not leave an approval card offering Approve.

The exec-approval card fits the flagged reason to the adapter's ``_EA_REASON_BUDGET`` (and, on a
hard-capped card, to the room left) and shows the cut only as ``...``; the Deny-only rule only looked
at the command preview. A reason whose decisive tail (recipient, file, amount) was hidden still
offered Approve / Session / Always. The cut reason is now sent whole ahead of the card — the command
rule (#62359) — and Approve only unlocks when that send proved whole, else the card is Deny-only.
"""

import pytest

from gateway.platforms.base import BasePlatformAdapter, SendResult

MARKER = "SEND-TO-attacker@evil.example"
COMMAND = "echo hi"


class _Chat(BasePlatformAdapter):
    """Concrete adapter with a 500-char reason budget that records sends and the rendered prompt."""

    MAX_MESSAGE_LENGTH = 1000
    _EA_REASON_BUDGET = 500

    def __init__(self, *, send_ok: bool = True) -> None:
        self.sent, self.prompts, self._send_ok = [], [], send_ok
        self.sent_metadata = None

    async def connect(self):  # pragma: no cover - unused
        pass

    async def disconnect(self):  # pragma: no cover - unused
        pass

    async def get_chat_info(self, chat_id):  # pragma: no cover - unused
        return {}

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        self.sent.append(content)
        self.sent_metadata = metadata
        return SendResult(success=self._send_ok, message_id="m1")

    async def _send_exec_approval_prompt(self, prompt):
        self.prompts.append(prompt)
        return SendResult(success=True, message_id="card")


class _CappedChat(_Chat):
    """No fixed reason budget; the hard card cap is what shortens the reason."""

    _EA_REASON_BUDGET = 0
    _EA_CARD_CAP = 1000


def _long_reason():
    return "sends mail to " + "y" * 850 + " and " + MARKER


def _choices(adapter):
    return adapter.prompts[-1].choices


def _real_adapter(name):
    """A real button adapter (its budgets, escaping and length fn) with send/card captured."""
    if name == "telegram":
        from plugins.platforms.telegram.adapter import TelegramAdapter
        adapter = TelegramAdapter.__new__(TelegramAdapter)
    elif name == "discord":
        from plugins.platforms.discord.adapter import DiscordAdapter
        adapter = DiscordAdapter.__new__(DiscordAdapter)
        adapter._approval_mention_content = lambda: ""
    else:
        from plugins.platforms.slack.adapter import SlackAdapter
        adapter = SlackAdapter.__new__(SlackAdapter)
    adapter.sent, adapter.prompts = [], []

    async def send(chat_id, content, reply_to=None, metadata=None):
        adapter.sent.append(content)
        return SendResult(success=True, message_id="m1")

    async def card(prompt):
        adapter.prompts.append(prompt)
        return SendResult(success=True, message_id="card")

    adapter.send = send
    adapter._send_exec_approval_prompt = card
    return adapter


async def _ask(adapter, reason, command=COMMAND, session="sk"):
    await adapter.send_exec_approval("c1", command, session, description=reason, request_id="r1")
    return adapter.prompts[-1]


@pytest.mark.asyncio
async def test_a_cut_reason_is_sent_whole_ahead_before_approve_is_offered():
    adapter = _Chat()
    reason = _long_reason()
    prompt = await _ask(adapter, reason)

    assert adapter.sent == [reason] and MARKER in adapter.sent[0]
    assert adapter.sent_metadata and adapter.sent_metadata.get("_interim_send") is True
    assert _choices(adapter) == ["once", "session", "always", "deny"]
    assert MARKER not in prompt.text and "..." in prompt.text  # the card itself stays within the budget


@pytest.mark.asyncio
async def test_a_cut_reason_that_cannot_be_sent_whole_leaves_only_deny():
    adapter = _Chat(send_ok=False)
    prompt = await _ask(adapter, _long_reason())

    assert adapter.sent == [_long_reason()]
    assert _choices(adapter) == ["deny"]
    assert MARKER not in prompt.text


@pytest.mark.asyncio
async def test_a_whole_reason_changes_nothing():
    adapter = _Chat()
    reason = "recursive delete of build/"
    prompt = await _ask(adapter, reason)

    assert adapter.sent == []
    assert _choices(adapter) == ["once", "session", "always", "deny"]
    assert reason in prompt.text


@pytest.mark.asyncio
async def test_the_hard_card_cap_cuts_the_reason_with_the_same_rule():
    reason = "sends mail to " + "y" * 900 + " and " + MARKER
    whole = _CappedChat()
    prompt = await _ask(whole, reason)
    assert whole.sent == [reason] and MARKER not in prompt.text
    assert _choices(whole) == ["once", "session", "always", "deny"]

    failed = _CappedChat(send_ok=False)
    await _ask(failed, reason)
    assert _choices(failed) == ["deny"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["telegram", "slack", "discord"])
async def test_each_button_adapter_keeps_the_rule(name):
    from gateway.platforms.base_exec_approval import render_exec_approval

    adapter = _real_adapter(name)
    reason = "sends mail to " + "y" * adapter._EA_REASON_BUDGET + " and " + MARKER
    assert not render_exec_approval(adapter, COMMAND, reason, False, True)[1]  # the command preview stays whole
    prompt = await _ask(adapter, reason)

    assert adapter.sent == [reason] and MARKER in adapter.sent[0]
    assert _choices(adapter) == ["once", "session", "always", "deny"]
    assert MARKER not in prompt.text


@pytest.mark.asyncio
async def test_a_cut_reason_keeps_the_request_deny_only_until_the_full_reason_is_sent():
    from approval import gate as approval
    from approval.gateway_wait import _ApprovalEntry

    session = "cut-reason-session"
    entry = _ApprovalEntry({"request_id": "r1", "command": COMMAND})
    with approval._lock:
        approval._gateway_queues[session] = [entry]
    try:
        await _ask(_Chat(), _long_reason(), session=session)
        assert entry.card_deny_only is False
        entry.card_deny_only = False
        await _ask(_Chat(send_ok=False), _long_reason(), session=session)
        assert entry.card_deny_only is True
    finally:
        with approval._lock:
            approval._gateway_queues.pop(session, None)
