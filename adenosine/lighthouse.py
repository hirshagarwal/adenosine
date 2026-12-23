"""Trusted, one-way capture from a Lighthouse TranscriptStore."""
from .stores import SQLiteStore


def ingest_transcript(store: SQLiteStore, transcripts, transcript_id: str, *,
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

    # Lighthouse allows longer titles and more tags than the archive.
    title = " ".join(first["title"].split())[:240]
    topics = [" ".join(tag.split()) for tag in first["tags"][:16]]
    return store.ingest("".join(chunks), title=title, topics=topics, media="transcript",
                        date=date or first["updated_at"][:10], author=author,
                        origin=origin, fidelity=fidelity, private_topic=private_topic,
                        replaces=replaces)
