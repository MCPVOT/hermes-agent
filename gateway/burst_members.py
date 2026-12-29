"""Member identities of a merged same-sender burst, so admission dedupes per provider message.

A busy text or photo burst merges into one pending event (``merge_pending_message_event``): the head
keeps its own provider id while its text and attachments are the whole burst. The admission ledger
keys a row by that head id, so replaying the same provider messages after a restart with different
burst boundaries compared the head id against different content — a new member was dropped by the
conflict under the head id, and a member a merged row already covered was admitted again under its
own id (#177881).

Every message a merge absorbed is recorded on the surviving event (id, text, attachment shape, reply)
and rides the admission envelope (``native_text_v1.burst_members``). Admission drops the members the
ledger already covers and joins what remains with the merge rules that built the event, so each
provider message contributes once whatever the grouping. A single message keeps the old payload
(field omitted), and an older merged row (no members) still replays by its joined text.
"""
from __future__ import annotations


def _padded(values, length):
    values = list(values or ())
    return values + [None] * max(0, length - len(values))


def member_of(event) -> dict:
    """The admission-side identity of one message: provider id, text, attachment shape, reply."""
    count = len(event.media_urls or ())
    member = {
        "id": event.message_id,
        "text": event.text or "",
        "type": getattr(getattr(event, "message_type", None), "value", str(event.message_type)),
        "media_count": count,
        "media_types": list(event.media_types or ()),
        "media_text_inlined": _padded(event.media_text_inlined, count),
        "media_filenames": [name or "" for name in _padded(event.media_filenames, count)],
    }
    if getattr(event, "reply_to_text", None):
        member["reply"] = list(event.reply_context())
    return member


def record_member(existing, event) -> None:
    """Append *event*'s identity to *existing*'s member list, seeding it with *existing* itself.

    Call before the merge mutates *existing*: the first member is the head as it stood before
    absorbing anything. An *event* that already absorbed members brings all of them along."""
    members = getattr(existing, "_burst_members", None)
    if members is None:
        members = existing._burst_members = [member_of(existing)]
    carried = getattr(event, "_burst_members", None)
    members.extend([dict(member) for member in carried] if carried else [member_of(event)])


def is_merged(event) -> bool:
    return len(getattr(event, "_burst_members", None) or ()) > 1


def merged_fields(members: list) -> dict:
    """The text/media/message type a merged event carries for *members* in arrival order.

    Same rules as ``merge_pending_message_event``: a photo on either side (or a photo pair) merges
    captions with ``_merge_caption`` and concatenates media; two plain texts join with
    ``append_text``; the first reply context wins."""
    from gateway.platforms.base import BasePlatformAdapter
    from gateway.platforms.helpers import append_text

    head, rest = members[0], members[1:]
    fields = {"text": head.get("text") or "", "media_count": head.get("media_count") or 0,
              "media_types": list(head.get("media_types") or ()),
              "media_text_inlined": list(head.get("media_text_inlined") or ()),
              "media_filenames": list(head.get("media_filenames") or ()),
              "type": head.get("type") or "text", "reply": head.get("reply")}
    for member in rest:
        incoming_media = bool(member.get("media_count"))
        both_photo = fields["type"] == "photo" and member.get("type") == "photo"
        if both_photo or fields["media_count"] or incoming_media:
            if both_photo or incoming_media:
                fields["media_count"] += member.get("media_count") or 0
                fields["media_types"] += member.get("media_types") or []
                fields["media_text_inlined"] += member.get("media_text_inlined") or []
                fields["media_filenames"] += member.get("media_filenames") or []
            if member.get("text"):
                fields["text"] = BasePlatformAdapter._merge_caption(fields["text"], member["text"])
            if fields["type"] == "photo" or member.get("type") == "photo":
                fields["type"] = "photo"
            elif fields["type"] == "text" and member.get("type") != "text":
                fields["type"] = member.get("type")
        elif fields["type"] == "text" and member.get("type") == "text":
            if member.get("text"):
                fields["text"] = append_text(fields["text"], member["text"])
        if fields["reply"] is None and member.get("reply") is not None:
            fields["reply"] = member["reply"]
    return fields


def payload_members(payload: dict) -> list:
    """The provider messages a native payload carries: its recorded burst members, else the one
    message its envelope names. Empty when it has no provider id (a uuid-keyed admission)."""
    envelope = payload.get("native_text_v1") or {}
    members = envelope.get("burst_members")
    if members and all(isinstance(member, dict) for member in members):
        return list(members)
    message_id = (envelope.get("event") or {}).get("message_id")
    return [{"id": message_id}] if message_id else []


def rebuild_payload(payload: dict, kept: list) -> dict:
    """*payload* rewritten for the surviving ``(original_index, member)`` pairs *kept* (arrival order,
    at least one): text and attachment fields re-joined with the merge rules, the captured media
    records re-sliced by each member's attachment count, the envelope re-keyed on the first survivor's
    provider id, and ``burst_members`` kept only while more than one member remains."""
    from copy import deepcopy

    originals = payload_members(payload)
    members = [member for _, member in kept]
    fields = merged_fields(members)
    envelope = deepcopy(payload["native_text_v1"])
    event = envelope["event"]
    event["message_id"] = members[0].get("id", event.get("message_id"))
    reply = fields.get("reply") if fields.get("reply") is not None else (None, None, None, None, False)
    for name, value in zip(("reply_to_message_id", "reply_to_text", "reply_to_author_id",
                            "reply_to_author_name", "reply_to_is_own_message"), reply):
        event[name] = value
    captured = envelope.get("media") or []
    for name in ("media_types", "media_text_inlined", "media_filenames"):
        event.pop(name, None)
    if fields["media_count"]:
        kept_index = {index for index, _ in kept}
        survivors, offset = [], 0
        for index, member in enumerate(originals):
            count = member.get("media_count") or 0
            if index in kept_index:
                survivors.extend(captured[offset:offset + count])
            offset += count
        if captured:
            envelope["media"] = survivors
        event["media_types"] = fields["media_types"]
        event["media_text_inlined"] = fields["media_text_inlined"]
        if any(fields["media_filenames"]):
            event["media_filenames"] = fields["media_filenames"]
    else:
        envelope.pop("media", None)
    if len(members) > 1:
        envelope["burst_members"] = members
    else:
        envelope.pop("burst_members", None)
    if fields["type"] not in ("text", "command"):
        envelope["message_type"] = fields["type"]
    else:
        envelope.pop("message_type", None)
    return {"text": fields["text"], "native_text_v1": envelope}


def filter_payload(payload: dict, rows: list, *, request_id: str):
    """Drop the members *rows* (this principal's admission rows for the session) already cover.

    Returns ``(request_id, payload, existing_row)``: unchanged when every member is new; the payload
    rebuilt for the survivors keyed on the first survivor's id when some are new; and
    ``existing_row`` — the row that already holds every member — when none are, i.e. a replay of
    input already admitted. A row covers its own ``request_id`` and every id in its recorded
    ``burst_members``; an older merged row (no members recorded) also covers a burst whose joined
    text it already holds under its head id."""
    members = payload_members(payload)
    if not members:
        return request_id, payload, None
    merged = len(members) > 1
    covered = {}
    for row in rows:
        env = (row.payload or {}).get("native_text_v1") or {}
        recorded = env.get("burst_members") or ()
        member_ids = [member.get("id") for member in recorded if isinstance(member, dict) and member.get("id")]
        if merged:
            # The whole burst is filtered: a member any row covers (its head id or one it recorded
            # absorbing) drops out, and the rest are re-joined.
            for mid in [row.request_id, *member_ids]:
                if mid:
                    covered.setdefault(mid, row)
            # An older merged row recorded no members: its joined text under the head id is the burst.
            if (not recorded and payload.get("text") and row.request_id == members[0].get("id")
                    and (row.payload or {}).get("text") == payload.get("text")):
                for member in members:
                    if member.get("id"):
                        covered.setdefault(member["id"], row)
        else:
            # One message replayed alone: covered only as a member a merged row absorbed. Its own id
            # keeps the admission digest's verdict — an exact replay returns the row, changed text
            # still refuses with a conflict.
            for mid in member_ids:
                if mid != row.request_id:
                    covered.setdefault(mid, row)
    kept = [(index, member) for index, member in enumerate(members) if member.get("id") not in covered]
    if len(kept) == len(members):
        return request_id, payload, None
    if not kept:
        return request_id, payload, covered.get(members[0].get("id"))
    rebuilt = rebuild_payload(payload, kept)
    return str(kept[0][1].get("id") or request_id), rebuilt, None
