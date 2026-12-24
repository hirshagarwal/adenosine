"""Convert host-supplied data into L3 units. These helpers never open a source."""
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import re

from .conversations import _snapshot
from .records import ExternalUnit, Turn, _exchange_spans, _transcript_turns, cuts


def exchange_unit(key, prompt, response, *, locator=None):
    """Build one exchange from known message boundaries, even with quoted roles."""
    if any(not isinstance(value, str) or not value.strip() for value in (prompt, response)):
        raise ValueError("Expected a completed question and response")
    question = f"Human: {prompt}"
    text = f"{question}\n\nAssistant: {response}"
    turns = (Turn("Human", 0, len(question)), Turn("Assistant", len(question) + 2, len(text)))
    return ExternalUnit(key, key if locator is None else locator, text, turns)


def _exchanges(text, turns, keys=None):
    for index, (start, _, _, group) in enumerate(_exchange_spans(text, turns)):
        # Exclude inter-message separators after a reply. Appending another
        # question should not change the preceding exchange's content.
        end = group[-1].end
        local = tuple(replace(t, start=t.start - start, end=t.end - start) for t in group)
        key = keys[group[0].start] if keys is not None else f"exchange:{index}"
        locator = f"message:{key}" if keys is not None else f"chars:{start}:{end}"
        yield ExternalUnit(key, locator, text[start:end], turns=local)


def transcript_units(text):
    """Split labeled transcripts into exchanges, with a plain-text fallback."""
    turns = _transcript_turns(text)
    if turns:
        yield from _exchanges(text, turns)
    else:
        for index, (start, end, _) in enumerate(cuts(text)):
            yield ExternalUnit(f"passage:{index}", f"chars:{start}:{end}", text[start:end])


def claude_units(chat):
    """Index a single linear Claude JSON chat using original message UUIDs."""
    result = _snapshot(chat)
    if isinstance(result, str):
        raise ValueError(f"Cannot index {result} chat")
    snapshot, turns = result
    keys = {t.start: m["uuid"] for t, m in zip(turns, chat["chat_messages"], strict=True)
            if t.start < t.end}
    yield from _exchanges(snapshot["content"], turns, keys)


def markdown_units(text):
    """One unit per ATX heading, with occurrence numbers for duplicate headings."""
    occurrences = Counter()
    heading = ""
    start = offset = 0
    fence = ""

    def section(end):
        content = text[start:end].rstrip("\r\n")
        if content.strip():
            occurrences[heading] += 1
            key = sha256(heading.encode()).hexdigest()[:24]
            yield ExternalUnit(f"section:{key}:{occurrences[heading]}",
                               f"chars:{start}:{start + len(content)}", content)

    for line in text.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)", line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif not fence and re.match(r"^ {0,3}#{1,6}(?:\s|$)", line):
            yield from section(offset)
            start, heading = offset, line.strip()
        offset += len(line)
    yield from section(offset)
