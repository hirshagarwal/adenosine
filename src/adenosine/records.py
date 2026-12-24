"""Portable records. Offsets count Unicode code points in the original text."""
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timezone
import json
import re
from uuid import uuid4


def today():
    return datetime.now(timezone.utc).date().isoformat()


def day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Use YYYY-MM-DD")
    return value


def identifier(prefix):
    return prefix + ":" + uuid4().hex


def label(value, maximum=120):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or not value.isprintable():
        raise ValueError(f"Expected a nonempty label up to {maximum} characters")
    return value.strip()


def strings(values, maximum=16):
    if not isinstance(values, (list, tuple)) or len(values) > maximum:
        raise ValueError(f"Expected at most {maximum} labels")
    return tuple(dict.fromkeys(label(v) for v in values))


def state_identity(private_topic, topic, item, fact):
    return json.dumps([private_topic, topic.casefold(), item.casefold(), fact.casefold()])


@dataclass(frozen=True)
class Record:
    ref: str
    content: str
    kind: str
    source: str | None = None
    date: str | None = None
    private_topic: str | None = None
    author: str = "legacy"
    title: str = ""
    origin: str = ""
    media: str = ""
    fidelity: str = "unknown"
    people: tuple[str, ...] = ()
    topics: tuple[str, ...] = ()
    speaker: str = ""
    start: int | None = None
    end: int | None = None
    previous: str | None = None
    following: str | None = None
    replaces: str | None = None
    item: str = ""
    fact: str = ""
    evidence: tuple[str, ...] = ()
    # These flags are computed on read, never accepted as proof.
    flags: tuple[str, ...] = ()

    def __post_init__(self):
        label(self.ref, 256)
        if (self.ref == "L1") != (self.kind == "context"):
            raise ValueError("Reserve L1 for current context")
        if self.ref == "L1" and self.private_topic is not None:
            raise ValueError("L1 is shared")
        if self.private_topic is not None:
            label(self.private_topic)
        if not isinstance(self.content, str) or "\x00" in self.content:
            raise ValueError("Expected text without null characters")
        for key in ("people", "topics", "evidence", "flags"):
            object.__setattr__(self, key, tuple(getattr(self, key)))

    @property
    def quotable(self):
        return self.kind in ("source", "passage") and self.fidelity == "verbatim"

    @property
    def identity(self):
        if self.kind == "state":
            return state_identity(self.private_topic, self.topics[0], self.item, self.fact)

    def dump(self):
        return json.dumps(asdict(self), ensure_ascii=False)


@dataclass(frozen=True)
class Page:
    record: Record
    offset: int
    next_offset: int | None
    reason: str = ""  # populated only for the extra, learned suggestion

    directory: tuple[str, ...] = ()

    def public(self):
        result = asdict(self)
        result["record"] = {k: v for k, v in result["record"].items()
                            if k in ("ref", "kind", "content") or v not in (None, "", (), [])}
        result["record"]["quotable"] = self.record.quotable
        return result


def page(record, start=0, size=4000, reason=""):
    if type(start) is not int or not 0 <= start <= len(record.content):
        raise ValueError("Invalid character offset")
    end = start + size
    return Page(replace(record, content=record.content[start:end]), start,
                end if end < len(record.content) else None, reason)


def cuts(text, size=1000):
    """Leave text untouched. Keep a speaker across continuation lines."""
    speaker = ""
    # Blank lines, headings and speaker changes start new units.
    pattern = r"(?m)(?=^#{1,6}\s|^(?:\[[^\]\n]{1,18}\]\s*)?[\w .'-]{1,48}:\s)|(?:\r?\n[ \t]*){2,}"
    start = 0
    for end in [m.end() for m in re.finditer(pattern, text)] + [len(text)]:
        if end <= start:
            continue
        lead = text[start:min(start+90, end)].lstrip()
        match = re.match(r"(?:\[[^\]\n]{1,18}\]\s*)?([\w .'-]{1,48}):\s", lead)
        if match:
            speaker = match[1].strip()
        elif lead.startswith("#"):
            speaker = ""
        while start < end:
            stop = min(start + size, end)
            if stop < end:
                split = max(text.rfind(c, start+size//2, stop) for c in (" ", "\n", "\t"))
                if split >= 0:
                    stop = split + 1
            if text[start:stop].strip():
                yield start, stop, speaker
            start = stop


def passages(source):
    spans = list(cuts(source.content))
    refs = [f"ev:{source.ref[4:]}:{i}" for i in range(len(spans))]
    for i, (start, end, speaker) in enumerate(spans):
        yield replace(source, ref=refs[i], content=source.content[start:end], kind="passage",
                      source=source.ref, replaces=None, start=start, end=end, speaker=speaker,
                      previous=refs[i-1] if i else None,
                      following=refs[i+1] if i+1 < len(refs) else None)
