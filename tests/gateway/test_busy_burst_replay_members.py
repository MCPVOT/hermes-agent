"""Regression for #177881: a busy burst replays per provider message, not per head id.

A same-sender text burst merges into the head event, which keeps the head's provider id while its
text is the whole burst. Replaying the same provider ids after a restart with different burst
boundaries compared that head id against different text: the admission conflicted under the head id
(a new member was dropped) and the members a merged row had already covered were admitted again by
their own ids (a member contributed twice). Member identities now travel with the merged admission,
so already committed members are filtered before joining the remaining text and every provider
message contributes once whatever the grouping.
"""

import asyncio

import pytest

from tests.waiting import async_wait_until


class _Busy:
    """The running turn the session holds: the first message of each round blocks on its gate."""

    def __init__(self):
        self.mid = None
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def hold(self, event):
        if self.mid is not None and event.message_id == self.mid and not self.release.is_set():
            self.started.set()
            await self.release.wait()


PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 24


async def _run(monkeypatch, tmp_path, pre, replay, texts, hold_ids, kinds=None):
    from gateway.config import GatewayConfig, Platform, PlatformConfig
    from gateway.platforms.base import SendResult
    from gateway.platforms.event import MessageEvent, MessageType
    from gateway.run import GatewayRunner
    from gateway.session_authority import initialize_session_authority
    from gateway.session_ingress_burst import holds_busy_burst
    from gateway.session_results import execution_result
    from plugins.platforms.discord.adapter import DiscordAdapter

    kinds = kinds or {}

    monkeypatch.setenv('DISCORD_ALLOWED_USERS', '42')
    runner = GatewayRunner(GatewayConfig(group_sessions_per_user=False))  # one shared room session
    adapter = DiscordAdapter(PlatformConfig(enabled=True, token='fixture-token', typing_indicator=False,
                                            extra={'group_sessions_per_user': False}))
    adapter._busy_text_debounce_seconds = 0.05
    adapter._busy_text_hard_cap_seconds = 5.0

    async def send(chat_id, content, reply_to=None, metadata=None):
        return SendResult(success=True, message_id='sent')
    monkeypatch.setattr(adapter, 'send', send)
    adapter.gateway_runner = runner
    runner.adapters = {Platform.DISCORD: adapter}
    authority = await initialize_session_authority(runner, profile_id='default', instance_id='owner')
    runner._wire_adapter_handlers(adapter, busy_text_mode='queue')
    busy = _Busy()
    held = set(hold_ids)
    executed = []

    async def turn(event, source, quick_key, run_generation):
        if event.message_id in held:
            busy.mid = event.message_id
            await busy.hold(event)
        executed.append((event.message_id, event.text))
        captured = execution_result.get()
        if captured is not None:
            captured['result'] = {'final_response': 'ok', 'messages': []}
        return 'ok'
    monkeypatch.setattr(runner, '_handle_message_with_agent', turn)

    def event(mid):
        source = adapter.build_source(chat_id='room', chat_type='group', user_id='42')
        if kinds.get(mid) == 'photo':
            path = tmp_path / f'{mid}.png'
            if not path.exists():
                path.write_bytes(PNG + mid.encode())
            return MessageEvent(text=texts.get(mid, ''), source=source, message_id=mid,
                                message_type=MessageType.PHOTO, media_urls=[str(path)], media_types=['image/png'])
        return MessageEvent(text=texts[mid], source=source, message_id=mid)

    async def round_(hold_id, bursts):
        busy.mid, busy.started, busy.release = hold_id, asyncio.Event(), asyncio.Event()
        await adapter.handle_message(event(hold_id))
        await asyncio.wait_for(busy.started.wait(), 10)
        key = adapter._event_session_key(event(hold_id))
        for burst in bursts:
            callers = []
            for mid in burst:
                e = event(mid)
                callers.append(asyncio.create_task(adapter.handle_message(e)))
                async with asyncio.timeout(5):
                    while not (holds_busy_burst(adapter, key) or e._gateway_accepted):
                        await asyncio.sleep(0)
            results = await asyncio.wait_for(asyncio.gather(*callers, return_exceptions=True), 10)
            assert not [r for r in results if isinstance(r, BaseException)], results
        busy.release.set()
        owner = runner.session_store.peek_session_id(runner.session_store._generate_session_key(event(hold_id).source))
        await async_wait_until(lambda: not authority.persistence.admissions.list(session_id=owner, pending_only=True),
                               timeout=10, what='committed rows drained')

    rounds = [('x0', pre), ('y0', replay)]
    for hold_id, bursts in rounds:
        await round_(hold_id, bursts)
    owner = runner.session_store.peek_session_id(
        runner.session_store._generate_session_key(event(next(iter(pre))[0]).source))
    rows = authority.persistence.admissions.list(session_id=owner, pending_only=False)
    await asyncio.to_thread(runner.session_store.close_all_db_handles)
    return executed, [(r.request_id, r.payload['text'], len(r.payload['native_text_v1'].get('media') or ()),
                       r.payload['native_text_v1'].get('burst_members')) for r in rows]


TEXTS = {'a': 'alpha', 'b': 'same text', 'c': 'charlie', 'd': 'same text', 'x0': 'busy-one', 'y0': 'busy-two'}


@pytest.mark.asyncio
async def test_a_merged_burst_replayed_separately_does_not_contribute_its_member_twice(monkeypatch, tmp_path):
    executed, rows = await _run(monkeypatch, tmp_path, pre=[['a', 'b']], replay=[['a'], ['b']],
                                texts=TEXTS, hold_ids={'x0', 'y0'})
    burst_rows = [(rid, text) for rid, text, _, _ in rows if rid not in {'x0', 'y0'}]
    assert burst_rows == [('a', 'alpha\nsame text')]
    assert [(m, t) for m, t in executed if m not in {'x0', 'y0'}] == [('a', 'alpha\nsame text')]


@pytest.mark.asyncio
async def test_a_replay_merged_around_a_committed_member_still_admits_the_new_one(monkeypatch, tmp_path):
    executed, rows = await _run(monkeypatch, tmp_path, pre=[['a']], replay=[['a', 'b']],
                                texts=TEXTS, hold_ids={'x0', 'y0'})
    burst_rows = [(rid, text) for rid, text, _, _ in rows if rid not in {'x0', 'y0'}]
    assert burst_rows == [('a', 'alpha'), ('b', 'same text')]
    assert [(m, t) for m, t in executed if m not in {'x0', 'y0'}] == [('a', 'alpha'), ('b', 'same text')]


@pytest.mark.asyncio
async def test_each_provider_message_contributes_once_when_boundaries_change(monkeypatch, tmp_path):
    executed, rows = await _run(monkeypatch, tmp_path, pre=[['a', 'b'], ['c']], replay=[['a'], ['b'], ['c', 'd']],
                                texts=TEXTS, hold_ids={'x0', 'y0'})
    burst_rows = [(rid, text) for rid, text, _, _ in rows if rid not in {'x0', 'y0'}]
    assert burst_rows == [('a', 'alpha\nsame text'), ('c', 'charlie'), ('d', 'same text')]
    assert [(m, t) for m, t in executed if m not in {'x0', 'y0'}] == [
        ('a', 'alpha\nsame text'), ('c', 'charlie'), ('d', 'same text')]


@pytest.mark.asyncio
async def test_unchanged_grouping_is_an_exact_replay(monkeypatch, tmp_path):
    """Control: the same burst boundaries add no row and run nothing again."""
    executed, rows = await _run(monkeypatch, tmp_path, pre=[['a', 'b'], ['c']], replay=[['a', 'b'], ['c']],
                                texts=TEXTS, hold_ids={'x0', 'y0'})
    burst_rows = [(rid, text) for rid, text, _, _ in rows if rid not in {'x0', 'y0'}]
    assert burst_rows == [('a', 'alpha\nsame text'), ('c', 'charlie')]
    assert [(m, t) for m, t in executed if m not in {'x0', 'y0'}] == [('a', 'alpha\nsame text'), ('c', 'charlie')]


@pytest.mark.asyncio
async def test_a_photo_burst_replayed_separately_keeps_one_turn_per_photo(monkeypatch, tmp_path):
    """Sibling class: a photo album's members are deduped the same way, attachments included."""
    executed, rows = await _run(monkeypatch, tmp_path, pre=[['p1', 'p2']], replay=[['p1'], ['p2']],
                                texts=TEXTS, hold_ids={'x0', 'y0'}, kinds={'p1': 'photo', 'p2': 'photo'})
    burst_rows = [(rid, media) for rid, _, media, _ in rows if rid not in {'x0', 'y0'}]
    assert burst_rows == [('p1', 2)]
    assert [m for m, _ in executed if m not in {'x0', 'y0'}] == ['p1']


@pytest.mark.asyncio
async def test_a_photo_merged_around_a_committed_photo_admits_only_the_new_attachment(monkeypatch, tmp_path):
    executed, rows = await _run(monkeypatch, tmp_path, pre=[['p1']], replay=[['p1', 'p2']],
                                texts=TEXTS, hold_ids={'x0', 'y0'}, kinds={'p1': 'photo', 'p2': 'photo'})
    burst_rows = [(rid, media) for rid, _, media, _ in rows if rid not in {'x0', 'y0'}]
    assert burst_rows == [('p1', 1), ('p2', 1)]
    assert [m for m, _ in executed if m not in {'x0', 'y0'}] == ['p1', 'p2']
