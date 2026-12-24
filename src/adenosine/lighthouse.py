"""Trusted indexing and optional transcript snapshot capture for Lighthouse."""
from collections.abc import Mapping
from typing import Any, Protocol

from .records import ExternalExpansion, ExternalSource, ExternalUnit
from .storage import ExternalIndexStore, SnapshotStore
from .stores import LighthouseStore as LighthouseStore
from .units import transcript_units


class TranscriptReader(Protocol):
    def read(self, transcript_id: str, /, *, offset: int,
             revision: int | None) -> Mapping[str, Any]: ...


def ingest_transcript(store: SnapshotStore, transcripts: TranscriptReader, transcript_id: str, *,
                      author: str, fidelity: str, private_topic: str | None = None,
                      date: str | None = None, revision: int | None = None,
                      replaces: str | None = None) -> str:
    """Copy one complete revision and return its Adenosine source reference.

    Pass a Lighthouse TranscriptStore instance. The caller controls scope, fidelity
    and version lineage. A changed or incomplete read never reaches the archive.
    """
    origin = f"transcript:{transcript_id}"
    if replaces is not None:
        prior = store.get(replaces)
        if not prior or prior.origin != origin:
            raise ValueError("Expected a prior snapshot of this transcript")

    first, text = _read_transcript(transcripts, transcript_id, revision)
    # Lighthouse allows longer titles and more tags than the archive.
    title = " ".join(first["title"].split())[:240]
    topics = [" ".join(tag.split()) for tag in first["tags"][:16]]
    return store.ingest(text, title=title, topics=topics, media="transcript",
                        date=date or first["updated_at"][:10], author=author,
                        origin=origin, fidelity=fidelity, private_topic=private_topic,
                        replaces=replaces)


def _read_transcript(transcripts, transcript_id, revision):
    """Read one complete, revision-pinned transcript before updating the index."""
    offset = 0
    chunks = []
    while True:
        page = transcripts.read(transcript_id, offset=offset, revision=revision)
        if offset == 0:
            first = page
            if revision is None:
                revision = page["revision"]
        if (page["id"] != transcript_id or page["revision"] != revision
                or page["offset"] != offset or page["chars"] != first["chars"]):
            raise ValueError("Transcript changed during capture")
        chunk = page["content"]
        chunks.append(chunk)
        offset += len(chunk)
        if page["next_offset"] is None:
            if offset != first["chars"]:
                raise ValueError("Incomplete transcript")
            break
        if not chunk or page["next_offset"] != offset or offset >= first["chars"]:
            raise ValueError("Invalid transcript pagination")
    return first, "".join(chunks)


def index_transcript(store: ExternalIndexStore, transcripts: TranscriptReader, transcript_id, *, author, fidelity,
                     private_topic=None, revision=None, expected_revision=None):
    """Reconcile a complete Lighthouse revision without storing the L4 transcript."""
    first, text = _read_transcript(transcripts, transcript_id, revision)
    return store.index_external(
        ExternalSource("lighthouse", "transcript", transcript_id),
        str(first["revision"]), transcript_units(text), replace=True,
        title=" ".join(first["title"].split())[:240], date=first["updated_at"][:10],
        topics=[" ".join(tag.split()) for tag in first["tags"][:16]],
        author=author, fidelity=fidelity, private_topic=private_topic,
        expected_revision=expected_revision,
    )


def index_markdown(store: ExternalIndexStore, path: str, text: str, *, revision: str,
                   title: str, date: str, author: str, private_topic: str | None = None,
                   expected_revision: str | None = None) -> str:
    """Index the complete Markdown file as a single verbatim L3 passage."""
    source = ExternalSource("lighthouse", "markdown", path)
    unit = ExternalUnit("document", f"chars:0:{len(text)}", text)
    return store.index_external(
        source, revision, [unit], replace=True, title=title, date=date,
        author=author, fidelity="verbatim", private_topic=private_topic,
        expected_revision=expected_revision,
    )


class TranscriptAdapter:
    """Resolve a pinned window through a host-authorized Lighthouse reader."""

    def __init__(self, transcripts: TranscriptReader, *, private_topic=None):
        self.transcripts = transcripts
        self.private_topic = private_topic

    def expand(self, reference, *, private_topic, before, after):
        if private_topic != self.private_topic:
            raise PermissionError("Transcript reader scope mismatch")
        _, text = _read_transcript(self.transcripts, reference.source.source_id,
                                   int(reference.revision))
        units = list(transcript_units(text))
        for i, unit in enumerate(units):
            if unit.key == reference.key and unit.locator == reference.locator:
                window = units[max(0, i - before):i + after + 1]
                return ExternalExpansion(reference, private_topic, tuple(window))
        raise ValueError("Exchange missing from the pinned transcript")
