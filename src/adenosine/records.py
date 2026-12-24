"""Portable records. Offsets count Unicode code points in the original text."""
import calendar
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


def strings(values, maximum=16, *, label_maximum=120):
    if not isinstance(values, (list, tuple)) or len(values) > maximum:
        raise ValueError(f"Expected at most {maximum} labels")
    return tuple(dict.fromkeys(label(v, label_maximum) for v in values))


def state_identity(private_topic, topic, item, fact):
    return json.dumps([private_topic, topic.casefold(), item.casefold(), fact.casefold()])


def metadata(record):
    fields = [record.ref, record.title, record.item, record.fact, record.speaker,
              *record.people, *record.topics, record.date or "", record.media]
    if record.date and len(record.date) >= 7 and record.date[5:7].isdigit():
        month = int(record.date[5:7])
        if 1 <= month <= 12:
            fields.extend([calendar.month_name[month], calendar.month_abbr[month]])
    return " ".join(filter(None, fields))


@dataclass(frozen=True)
class Turn:
    """A labeled message span in the L4 source, in Unicode code points."""
    speaker: str
    start: int
    end: int

    def __post_init__(self):
        if (self.speaker not in ("Human", "Assistant") or type(self.start) is not int
                or type(self.end) is not int or not 0 <= self.start <= self.end):
            raise ValueError("Invalid conversation turn")


def _external_label(value, maximum):
    if label(value, maximum) != value:
        raise ValueError("External identifiers cannot have surrounding whitespace")
    value.encode("utf-8")


@dataclass(frozen=True)
class ExternalSource:
    provider: str
    source_type: str
    source_id: str

    def __post_init__(self):
        _external_label(self.provider, 120)
        _external_label(self.source_type, 120)
        _external_label(self.source_id, 1024)


@dataclass(frozen=True)
class ExternalReference:
    source: ExternalSource
    revision: str
    key: str | None = None
    locator: str | None = None

    def __post_init__(self):
        if isinstance(self.source, dict):
            object.__setattr__(self, "source", ExternalSource(**self.source))
        if not isinstance(self.source, ExternalSource):
            raise TypeError("Expected an external source")
        _external_label(self.revision, 1024)
        if (self.key is None) != (self.locator is None):
            raise ValueError("A unit reference needs a key and locator")
        if self.key is not None:
            _external_label(self.key, 1024)
            _external_label(self.locator, 4096)


@dataclass(frozen=True)
class ExternalUnit:
    """Searchable text with a stable key and a host-defined revision-specific locator."""
    key: str
    locator: str
    content: str
    turns: tuple[Turn, ...] = ()

    def __post_init__(self):
        _external_label(self.key, 1024)
        _external_label(self.locator, 4096)
        if not isinstance(self.content, str) or not self.content.strip() or "\x00" in self.content:
            raise ValueError("An external unit needs text without null characters")
        self.content.encode("utf-8")
        turns = tuple(self.turns)
        end = 0
        for turn in turns:
            if not isinstance(turn, Turn) or not end <= turn.start <= turn.end <= len(self.content):
                raise ValueError("Expected ordered turns relative to the external unit")
            end = turn.end
        object.__setattr__(self, "turns", turns)


@dataclass(frozen=True)
class ExternalExpansion:
    """The adapter's revision and scope attestation and its ordered L4 exchanges."""
    reference: ExternalReference
    private_topic: str | None
    units: tuple[ExternalUnit, ...]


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
    turns: tuple[Turn, ...] = ()
    external: ExternalReference | None = None
    revision: int | None = None
    retired: bool | None = None

    def __post_init__(self):
        label(self.ref, 256)
        if (self.ref == "L1") != (self.kind == "context"):
            raise ValueError("Reserve L1 for current context")
        if self.ref == "L1" and self.private_topic is not None:
            raise ValueError("L1 is shared")
        if self.revision is not None and (self.kind not in ("context", "concept")
                or type(self.revision) is not int or self.revision < 1):
            raise ValueError("Invalid revision")
        if self.retired is not None and (self.kind != "concept" or self.retired is not True):
            raise ValueError("Only concepts can be retired")
        if self.private_topic is not None:
            label(self.private_topic)
        if not isinstance(self.content, str) or "\x00" in self.content:
            raise ValueError("Expected text without null characters")
        for key in ("people", "topics", "evidence", "flags"):
            object.__setattr__(self, key, tuple(getattr(self, key)))
        object.__setattr__(self, "turns", tuple(
            turn if isinstance(turn, Turn) else Turn(**turn) for turn in self.turns))
        if isinstance(self.external, dict):
            object.__setattr__(self, "external", ExternalReference(**self.external))
        if self.external is not None and (
                not isinstance(self.external, ExternalReference)
                or self.kind not in ("source", "passage")
                or (self.external.key is None) != (self.kind == "source")
                or (self.kind == "source" and self.content)):
            raise ValueError("Invalid external record")

    @property
    def quotable(self):
        return (self.kind in ("source", "passage") and self.fidelity == "verbatim"
                and not (self.kind == "source" and self.external is not None))

    @property
    def provenance(self):
        if self.external and self.external.source.provider == "lighthouse":
            return {"transcript": "ingested_transcript", "markdown": "legacy_memory"}.get(
                self.external.source.source_type)
        if self.kind in ("source", "passage") and self.media in ("chat", "transcript"):
            return "ingested_transcript"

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
    opening: str = ""

    def public(self):
        result = asdict(self)
        result["record"] = {k: v for k, v in result["record"].items()
                            if k in ("ref", "kind", "content") or v not in (None, "", (), [])}
        result["record"]["quotable"] = self.record.quotable
        if self.record.provenance:
            result["record"]["provenance"] = self.record.provenance
        if not self.opening:
            del result["opening"]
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


_CHAT_LINE = re.compile(
    r"^(?:(Human|Assistant):(?=[ \t\r\n]|$)| {0,3}(`{3,}|~{3,})([^\n]*))", re.I | re.M)


def _transcript_turns(text):
    """Infer roles in a plain labeled chat, skipping fenced examples."""
    starts = []
    active_fence = ""
    for match in _CHAT_LINE.finditer(text):
        speaker, fence, trailer = match.groups()
        if fence:
            if not active_fence:
                active_fence = fence
            elif fence.startswith(active_fence) and not trailer.strip():
                active_fence = ""
        elif not active_fence:
            starts.append((match.start(), speaker.capitalize()))
    if not starts or text[:starts[0][0]].strip():
        return ()
    ends = [start for start, _ in starts[1:]] + [len(text)]
    return tuple(Turn(speaker, start, start + len(text[start:end].rstrip("\r\n")))
                 for (start, speaker), end in zip(starts, ends))


def _exchange_spans(text, turns):
    groups = []
    group = []
    end = 0
    for turn in turns:
        if not isinstance(turn, Turn) or not end <= turn.start <= turn.end <= len(text):
            raise ValueError("Expected ordered turn spans within the source")
        end = turn.end
        if turn.speaker == "Human" and group:
            groups.append(tuple(group))
            group = []
        # A message with no visible text can still delimit two exchanges.
        if turn.start < turn.end:
            group.append(turn)
    if group:
        groups.append(tuple(group))
    starts = [0] + [group[0].start for group in groups[1:]]
    for start, end, group in zip(starts, starts[1:] + [len(text)], groups):
        speaker = group[0].speaker if all(turn.speaker == group[0].speaker for turn in group) else ""
        yield start, end, speaker, group


def passages(source, *, turns=None):
    if turns is None and source.media.casefold() in ("chat", "transcript"):
        turns = _transcript_turns(source.content)
    spans = list(_exchange_spans(source.content, turns)) if turns else []
    if not spans:
        spans = [(start, end, speaker, ()) for start, end, speaker in cuts(source.content)]
    refs = [f"ev:{source.ref[4:]}:{i}" for i in range(len(spans))]
    for i, (start, end, speaker, messages) in enumerate(spans):
        yield replace(source, ref=refs[i], content=source.content[start:end], kind="passage",
                      source=source.ref, replaces=None, start=start, end=end, speaker=speaker, turns=messages,
                      previous=refs[i-1] if i else None,
                      following=refs[i+1] if i+1 < len(refs) else None)


@dataclass(frozen=True)
class FetchResult:
    """Budgeted L2/L3 context. A fetch ID is returned only for captured requests."""
    hits: tuple[Page, ...]
    tokens: int
    token_budget: int
    fetch_id: str | None = None

    def public(self):
        return dict(hits=[hit.public() for hit in self.hits], tokens=self.tokens,
                    token_budget=self.token_budget, fetch_id=self.fetch_id)
