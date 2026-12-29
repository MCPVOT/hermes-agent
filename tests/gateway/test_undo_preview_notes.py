"""`/undo`'s chat reply shows the person's own words, never the gateway's own attachment notes (#176618).

A voice/attachment/document/image turn's durable user row opens with the note the gateway wrote for
the agent — a host path in it, often the account name — and may end with the ``@image:``/``@file:``
refs a media turn persists. ``/undo`` copied the first 200 characters of that row into the chat, so a
group saw the path. Only the reply preview peels those generated notes; the stored row, the replay
and ``/retry`` keep them.
"""

from __future__ import annotations

import pytest

from gateway.config import GatewayConfig
from gateway.platforms.base import Platform, SessionSource
from gateway.platforms.event import MessageEvent, MessageType
from gateway.run import GatewayRunner
from gateway.session import build_session_key

AUDIO_NOTE = (
    "[The user sent an audio file attachment: 'voice.ogg'. It is saved at: /home/ana/.hermes/cache/audio/voice.ogg. "
    "Its content is not inlined here. If the user's request involves what the audio contains, transcribe or "
    "process it yourself — for example by passing the path to a transcription or media tool — instead of asking "
    "the user to describe it. Only ask what to do with it if their intent is genuinely unclear.]")
DOC_NOTE = (
    "[The user sent a document: 'report.pdf'. It is saved at: /home/ana/.hermes/cache/documents/report.pdf. "
    "Its text is not inlined here (it's a binary format such as PDF or DOCX). To read it, extract the "
    "document's text yourself — for example with the terminal tool or the pdf skill's OCR support — before "
    "answering, instead of asking the user to paste the contents.]")
VOICE_TRANSCRIPT = '"remind me about the invoice"\n[User sent audio: /home/ana/.hermes/cache/audio/clip.ogg]'
NO_STT_VOICE = "[The user sent a voice message: /home/ana/.hermes/cache/audio/clip.ogg (duration: 0:04)]"
INAUDIBLE = ("[The user sent a voice message but it came through empty or inaudible — speech-to-text "
             "returned no words. Do not guess at the content; ask the user to resend or type it out.]")
AUDIO_PLACEHOLDER = "[User sent audio: /home/ana/.hermes/cache/audio/clip.ogg]"
IMAGE_REF = "@image:/home/ana/.hermes/cache/images/shot.png"
STEER_IMAGE = (
    "[The user attached an image with this message. It is saved at: /home/ana/.hermes/cache/images/shot.png. "
    "Its content is not inlined here: look at it yourself with vision_analyze using image_url: "
    "/home/ana/.hermes/cache/images/shot.png instead of asking the user to describe it.]")


class _Entry:
    session_id = "sid"
    last_prompt_tokens = 0


def _runner(store):
    runner = object.__new__(GatewayRunner)
    runner.config = GatewayConfig()
    runner.session_store = store
    store._store = store  # the facade property accepts a stub standing in for its own store
    runner._async_session_store = store
    runner._evict_cached_agent = lambda key: None
    runner._session_key_for_source = lambda source: build_session_key(source)
    return runner


def _event(text):
    source = SessionSource(platform=Platform.TELEGRAM, chat_id="-100123", chat_type="group", user_id="u1")
    return MessageEvent(text=text, message_type=MessageType.TEXT, source=source)


async def _undo_reply(stored):
    class _Store:
        async def get_or_create_session(self, source):
            return _Entry()

        async def rewind_session(self, sid, n):
            return {"target_text": stored, "turns_undone": 1, "rewound_count": 2}

    return await _runner(_Store())._handle_undo_command(_event("/undo"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "preview"),
    [
        (f"{AUDIO_NOTE}\n\nplease summarise this", "please summarise this"),
        (f"{DOC_NOTE}\n\nwhat does the table say?", "what does the table say?"),
        (f"{VOICE_TRANSCRIPT}\n\nmake it shorter", "make it shorter"),
        (f"{AUDIO_NOTE}\n\n{DOC_NOTE}\n\ntwo files", "two files"),
        (f"{AUDIO_PLACEHOLDER}\n\nand text", "and text"),
        (f"{STEER_IMAGE}\n\nis this a receipt?", "is this a receipt?"),
        (f"look at this\n{IMAGE_REF}", "look at this"),
        # A note with no caption left: nothing of the person's own, so a neutral label, never a path.
        (AUDIO_NOTE, "audio file"),
        (AUDIO_PLACEHOLDER, "audio file"),
        (DOC_NOTE, "attachment"),
        (VOICE_TRANSCRIPT, "voice message"),
        (NO_STT_VOICE, "voice message"),
        (INAUDIBLE, "voice message"),
        (IMAGE_REF, "photo"),
        (STEER_IMAGE, "photo"),
        # A message that merely starts its own sentence with brackets is the person's text: untouched.
        ("[The user sent an invoice] is what the subject said. Any news?",
         "[The user sent an invoice] is what the subject said. Any news?"),
    ],
)
async def test_undo_reply_shows_only_the_authors_own_words(stored, preview):
    reply = await _undo_reply(stored)

    assert f'Backed up to: "{preview}"' in reply
    assert "/home/ana" not in reply and "saved at:" not in reply


@pytest.mark.asyncio
async def test_undo_reply_keeps_a_plain_message_byte_for_byte():
    long_text = "x" * 250

    assert 'Backed up to: "hello there"' in await _undo_reply("hello there")
    assert f'Backed up to: "{long_text[:200]}..."' in await _undo_reply(long_text)


@pytest.mark.asyncio
async def test_retry_still_sends_the_notes_with_the_turn():
    stored = f"{AUDIO_NOTE}\n\nplease summarise this"
    sent = []

    class _Store:
        async def get_or_create_session(self, source):
            return _Entry()

        async def load_transcript(self, sid):
            return [{"role": "user", "content": stored}, {"role": "assistant", "content": "ok"}]

        async def rewrite_transcript(self, sid, truncated, active_only=True, reject_active_turn_lease=True):
            return True

    runner = _runner(_Store())
    runner._retry_readmission_reply = lambda source, text: None

    async def _handle_message(turn):
        sent.append(turn.text)
        return "sent"

    runner._handle_message = _handle_message

    await runner._handle_retry_command(_event("/retry"))

    assert sent == [stored]
