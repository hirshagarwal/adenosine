"""Streaming Claude export import for a single local archive writer."""
import json

from .records import Turn, day, label


def conversations(stream):
    """Decode one object at a time, growing the read size for large conversations."""
    decoder = json.JSONDecoder()
    size = 65536
    buf = ""

    def peek():
        nonlocal buf
        buf = buf.lstrip(" \n\r\t")
        while not buf:
            chunk = stream.read(size)
            if not chunk:
                return ""
            buf = chunk.lstrip(" \n\r\t")
        return buf[0]

    if peek() != "[":
        raise ValueError("Expected an array of conversations")
    buf = buf[1:]
    if peek() != "]":
        while True:
            if peek() != "{":
                raise ValueError("Expected a conversation object")
            while True:
                try:
                    chat, end = decoder.raw_decode(buf)
                    break
                except json.JSONDecodeError:
                    chunk = stream.read(max(size, len(buf)))
                    if not chunk:
                        raise
                    buf += chunk
            buf = buf[end:]
            separator = peek()
            if separator not in (",", "]"):
                raise ValueError("Expected a comma or closing bracket")
            yield chat
            if separator == "]":
                break
            buf = buf[1:]
    buf = buf[1:]
    if peek():
        raise ValueError("Unexpected data after conversation array")


def _snapshot(chat):
    origin = "claude:" + label(chat["uuid"])
    messages = chat["chat_messages"]
    if not isinstance(messages, list):
        raise ValueError("Invalid message list")
    seen = set()
    turns = []
    visible = []
    offset = 0
    for i, message in enumerate(messages):
        mid = label(message["uuid"])
        if mid in seen:
            raise ValueError("Repeated message ID")
        seen.add(mid)
        if i and message["parent_message_uuid"] != messages[i-1]["uuid"]:
            return "nonlinear"
        speaker = {"human": "Human", "assistant": "Assistant"}[message["sender"]]
        blocks = message["content"]
        if not isinstance(blocks, list):
            raise ValueError("Invalid content")
        # Flat message text can include reasoning and tool payloads.
        body = "\n".join(b["text"] for b in blocks if b["type"] == "text")
        if body.strip():
            text = f"{speaker}: {body}"
            start = offset + (2 if visible else 0)
            offset = start + len(text)
            visible.append(text)
            turns.append(Turn(speaker, start, offset))
        else:
            turns.append(Turn(speaker, offset, offset))
    if not visible:
        return "empty"
    name = "".join(c if c.isprintable() else " " for c in chat.get("name") or "")
    title = " ".join(name.split())[:240].strip() or "Untitled conversation"
    content = "\n\n".join(visible)
    if "\x00" in content:
        raise ValueError("Invalid transcript")
    content.encode("utf-8")
    snapshot = dict(origin=origin, content=content, title=title, date=day(chat["updated_at"][:10]),
                    media="chat", author="claude-export", fidelity="model")
    return snapshot, turns


def import_conversations(store, stream, *, private_topic=None):
    """Commit each new snapshot through SQLiteStore.ingest. Resume by scoped origin."""
    existing = {}
    for ref, origin in store.db.execute("""
        SELECT m.ref, json_extract(m.data, '$.origin')
        FROM catalog c JOIN memory m ON c.ref=m.ref
        WHERE c.kind='source' AND c.privacy IS ? AND c.replaces IS NULL
          AND json_extract(m.data, '$.origin') GLOB 'claude:*'
        """, (private_topic,)):
        existing[origin] = ref

    counts = dict(total=0, imported=0, unchanged=0, changed=0, nonlinear=0, empty=0, invalid=0)
    for chat in conversations(stream):
        counts["total"] += 1
        try:
            snapshot = _snapshot(chat)
        except (KeyError, TypeError, ValueError):
            counts["invalid"] += 1
            continue
        if isinstance(snapshot, str):
            counts[snapshot] += 1
            continue
        snapshot, turns = snapshot
        origin = snapshot["origin"]
        if origin in existing:
            previous = store.get(existing[origin])
            same = all(getattr(previous, k) == v for k, v in snapshot.items())
            counts["unchanged" if same else "changed"] += 1
            continue
        existing[origin] = store.ingest(**snapshot, private_topic=private_topic, turns=turns)
        counts["imported"] += 1
    return counts
