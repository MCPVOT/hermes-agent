"""Inbound attachment re-homing for multiplexed gateways and the durable form of an image turn
(moved out of ``gateway/run_inbound.py``)."""

from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any

from gateway.platforms.event import MessageEvent
from hermes_constants import get_hermes_dir, get_hermes_home, get_routing_process_hermes_home, hermes_home_key
from terminal_backends.credential_files import to_agent_visible_cache_path

# Log-record parity with the origin module.
logger = logging.getLogger("gateway.run")


_OBSERVED_DIRS = {"document": "documents", "image": "images", "audio": "audio", "video": "videos"}


def observed_media_text(content: str, metadata: dict | None) -> str:
    """Render the observation in this turn, without changing the saved transcript or its caption."""
    media = (metadata or {}).get("observed_media")
    if isinstance(media, dict) and isinstance(media.get("length"), int):
        kind = media.get("kind")
        prefix = content[:-media["length"]] + f"[{kind} '{media.get('name')}'"
    else:
        # Older rows have only the generated final line. Never resolve a path from chat text.
        prefix, _, location = content.rpartition(" saved at: ")
        if "] (not attached inline; to look at it use " not in location:
            return content
        kind = prefix.rpartition("\n")[2].partition(" '")[0].removeprefix("[")
    if not isinstance(kind, str) or kind not in _OBSERVED_DIRS:
        return content
    root = get_hermes_dir(f"cache/{_OBSERVED_DIRS[kind]}", f"{kind}_cache")
    return content if to_agent_visible_cache_path(str(root)) else f"{prefix} unavailable in this sandbox]"


# The generated notes a gateway turn prepends before the person's own words, by the fixed prefix each
# generator writes and the media kind it names (the label an empty preview falls back to).
_LEADING_NOTE_KINDS = (
    ("[The user sent an audio file attachment: ", "audio"),
    ("[The user sent a video attachment: ", "video"),
    ("[The user sent a document: ", "attachment"),
    ("[The user sent a text document: ", "attachment"),
    ("[The user sent a voice message: ", "voice"),
    ("[The user sent a voice message but it came through empty or inaudible", "voice"),
    ("[voice message could not be transcribed", "voice"),
    ("[The user sent an image. File unavailable", "photo"),
    ("[The user sent an image~ ", "photo"),
    ("[The user sent an image but ", "photo"),
    ("[The user attached an image with this message. ", "photo"),
    ("[User sent an image: ", "photo"),
    ("[User sent audio: ", "audio"),
    ("[User sent a video: ", "video"),
    ("[User sent a file: ", "attachment"),
)
# A line that is nothing but the machine refs ``durable_user_text`` writes for a media turn.
_REF_LINE = re.compile(r"^(?:@(?:image|file):\S+\s*)+$")

# The catalog's media-kind labels (all catalogs carry them), for a row with no authored words left
# after the peel: the reply says what the message was instead of echoing the gateway's note.
PREVIEW_KIND_LABELS = {
    "audio": "platform.telegram.media.kind_audio", "video": "platform.telegram.media.kind_video",
    "photo": "platform.telegram.media.kind_photo", "voice": "platform.telegram.media.kind_voice",
    "attachment": "platform.telegram.media.kind_attachment",
}


def _leading_note_kind(block: str) -> str | None:
    """The media kind of a generated leading note block, or None when the block is not one."""
    for prefix, kind in _LEADING_NOTE_KINDS:
        if block.startswith(prefix):
            return kind
    # The STT note (``audio_marker``): a quoted transcript line, then the ``[User sent audio: …]``
    # marker on its own line.
    quoted, sep, marker = block.rpartition("\n")
    if sep and quoted.startswith('"') and quoted.endswith('"') and marker.startswith("[User sent audio:"):
        return "voice"
    return None


def authored_preview_text(text: str) -> tuple[str, str | None]:
    """``(text, kind)``: the person's own words in a durable user row, for a reply shown in the chat.

    A gateway turn's row opens with the generated notes written for the agent (attachment, document,
    voice and image notes carrying the file's host path, the STT transcript marker, media
    placeholders) and may end with the ``@image:``/``@file:`` refs a media turn persists. A reply
    that echoes the row can post a host path — often the account name — into the chat. Only leading
    note blocks and ref-only lines are peeled, and *kind* names the media kind peeled (None when
    nothing was) so an empty remainder can be labelled instead. Nothing here writes: the stored row,
    the replay and ``/retry`` keep every note.
    """
    blocks = text.split("\n\n")
    index, kind = 0, None
    while index < len(blocks):
        block = blocks[index].strip()
        if not block:
            index += 1
            continue
        found = _leading_note_kind(block)
        if found is None:
            break
        kind, index = found, index + 1
    rest = "\n\n".join(blocks[index:])
    lines = rest.split("\n")
    kept = [line for line in lines if not _REF_LINE.match(line.strip())]
    if len(kept) != len(lines):
        if kind is None:
            kind = "photo" if "@image:" in rest else "attachment"
        rest = "\n".join(kept)
    if kind is None:
        return text, None
    return rest.strip(), kind


def audio_marker(transcript: str | None, visible: str | None) -> str:
    if transcript is not None:
        return f'"{transcript}"\n[User sent audio: {visible or "unavailable in this sandbox"}]'
    location = f'available at: {visible}' if visible else 'unavailable in this sandbox'
    return f'[voice message could not be transcribed automatically; the audio is {location}]'


def unavailable_attachment(text: str, raw: str) -> str:
    # Native admission retains the basename but replaces the adapter URL with a digest path.
    # Match only a generated reply suffix; never look up a path taken from the caption.
    path = Path(raw)
    if path.parent.parent.name == 'native-inputs':
        text = re.sub(r"(\[Replied-to \w+ '[^\n]*?') saved at: [^\n\]]*[/\\]" + re.escape(path.name) + r'\]',
                      r'\1 unavailable in this sandbox]', text)
    return text.replace(f'saved at: {raw}]', 'unavailable in this sandbox]').replace(raw, 'unavailable in this sandbox')


def _render_attachment(event: MessageEvent, raw: str, dest: str | None) -> None:
    # Queued voice turns consume the prepared transcript instead of event.text.
    pending = getattr(event, "_gateway_pending_stt_text", None)
    if dest and not pending and not event.text:
        return
    visible = to_agent_visible_cache_path(dest, host_spill=True) if dest else None

    def render(text: str) -> str:
        if not dest and raw not in text:
            return f"[File unavailable in this sandbox]\n{text}"
        if not visible:
            return unavailable_attachment(text, raw)
        return text.replace(raw, visible) if dest != raw else text

    event.text = render(event.text or '')
    if pending:
        # A cached note was rendered under the launch profile, whose SSH/Docker alias
        # cannot be recovered by translating its host path under the receiving profile.
        clips = getattr(event, '_gateway_pending_stt_clips', {})
        if raw in clips:
            transcript, note = clips[raw]
            updated = audio_marker(transcript, visible) if transcript is not None or 'the audio is ' in note else note
            pending = pending.replace(note, updated, 1)
            clips[dest or raw] = (transcript, updated)
            if dest and dest != raw:
                del clips[raw]
        pending = render(pending)
        event.__dict__["_gateway_pending_stt_text"] = pending


def _destination(src: Path, launch: Path, active: Path) -> Path | None:
    for kind, subdir in _OBSERVED_DIRS.items():
        modern, legacy = f'cache/{subdir}', f'{kind}_cache'
        for root in (launch / modern, launch / legacy):
            if src.is_relative_to(root):
                return get_hermes_dir(modern, legacy, home=active) / src.relative_to(root)
    if src.is_relative_to(launch / 'cache'):
        return active / src.relative_to(launch)
    return None


def rehome_inbound_media(event: MessageEvent) -> None:
    """Move adapter-cached attachments into the ACTIVE profile's ``cache/`` and repoint the event.

    Adapters download and cache an attachment BEFORE the gateway routes the event to a profile, so
    on a multiplexed gateway the file lands under the launch home while the routed turn's sandbox
    mounts (``get_cache_directory_mounts``) and vision's ``_media_cache_roots`` resolve the routed
    profile's ``cache/`` — the agent is handed a mounted, empty directory (#101134). Runs inside the
    routed scope at the shared preprocessing choke point (every adapter, every media kind).
    Even when no move is needed, the receiving terminal decides which notes may name the file.
    """
    if not event.media_urls:
        return
    active, launch = Path(get_hermes_home()), Path(get_routing_process_hermes_home())
    same = hermes_home_key(active) == hermes_home_key(launch)
    failed = []
    rewritten = list(event.media_urls)
    for i, raw in enumerate(event.media_urls):
        if not raw:
            continue
        src = Path(raw)
        dest = None if same else _destination(src, launch, active)
        if not dest:
            _render_attachment(event, raw, raw)
            continue
        try:
            if not src.is_file():
                raise FileNotFoundError(raw)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))
        except OSError:
            logger.warning("Could not move inbound attachment %s into the routed profile's cache", raw, exc_info=True)
            # Host consumers still need the bytes; only the annotation depends on terminal access.
            if src.is_file():
                _render_attachment(event, raw, raw)
                continue
            _render_attachment(event, raw, None)
            failed.append(i)
            continue
        rewritten[i] = str(dest)
        _render_attachment(event, raw, str(dest))
    event.media_urls = rewritten
    # Keep the parallel arrays aligned when a source cannot be used.
    if failed:
        for field in ('media_urls', 'media_types', 'media_text_inlined', 'media_filenames'):
            setattr(event, field, [item for i, item in enumerate(getattr(event, field)) if i not in failed])


def record_vision_note(event: Any, message_text: str, enriched: str, image_paths: list[str]) -> str:
    """``enriched``, remembering on *event* the exact text-mode vision note it put ahead of
    *message_text* (a description plus the host cache path, written for the model) so
    ``durable_user_text`` can swap it for image refs. Native routing adds no note."""
    noted = isinstance(enriched, str) and enriched != message_text and enriched.endswith(message_text)
    event._gateway_vision_note = (
        (enriched[:len(enriched) - len(message_text)], list(image_paths)) if noted else None)
    return enriched


def durable_user_text(event: Any, message_text: Any) -> Any:
    """Authored text for the durable user row: the Discord note peeled off
    (``strip_discord_triggering_note``) and this event's vision note swapped for
    ``@image:<path>`` refs, the form Desktop and Mobile render as a thumbnail under the typed
    text. Both notes keep riding ``message_text`` and so the replay-only ``api_content`` sidecar."""
    from gateway.run_inbound import strip_discord_triggering_note
    text = strip_discord_triggering_note(event, message_text)
    vision = getattr(event, "_gateway_vision_note", None)
    if not vision or not isinstance(text, str) or vision[0] not in text:
        return text
    from agent.context_references import format_reference_value
    note, image_paths = vision
    authored = text.replace(note, "", 1).rstrip("\n")
    present = set(authored.splitlines())
    refs = "\n".join(dict.fromkeys(
        ref for ref in (f"@image:{format_reference_value(p)}" for p in image_paths if os.path.exists(p))
        if ref not in present))
    if not refs:
        return authored or text
    return f"{authored}\n{refs}" if authored else refs


def unprepared_user_text(event: Any) -> str:
    """The durable user text of an event whose turn ended before its text was prepared: what the sender
    typed (references as chips, as a finished turn stores them) plus a ref per attachment the text does
    not name, so a message that is only a photo is not stored as nothing."""
    from agent.context_references import format_reference_value, parse_context_references, render_reference_chips
    from gateway.run import _event_media_is_image
    text = durable_user_text(event, event.text) if isinstance(event.text, str) else ""
    text = render_reference_chips(text, parse_context_references(text))
    refs = [f"@{'image' if _event_media_is_image(event, i) else 'file'}:{format_reference_value(path)}"
            for i, path in enumerate(event.media_urls or []) if path and path not in text]
    return "\n".join(part for part in (text, *refs) if part)
