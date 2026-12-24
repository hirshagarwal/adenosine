"""Storage contracts for hosts and model-independent memory operations."""
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any, ContextManager, Protocol

from .records import ExternalSource, ExternalUnit, Record, Turn


class RecordLookup(Protocol):
    def get(self, ref: str) -> Record | None: ...


class AssociationStore(RecordLookup, Protocol):
    def is_current(self, ref: str, until: str = "9999-12-31") -> bool: ...

    def pruned_links(self, until: str) -> Iterable[tuple[str, str, str]]: ...

    def uses(self, ref: str | None = None, *, until: str = "9999-12-31"
             ) -> Iterator[tuple[str, dict[str, Any]]]: ...

    def retrievals(self, *, until: str = "9999-12-31", include_prompt: bool = True,
                   recent: bool = False) -> Iterator[tuple[str, dict[str, Any]]]:
        """Yield public turns in capture order, or the latest 1000 newest first."""
        ...


class MemoryStore(AssociationStore, Protocol):
    """Records, candidates, and observations used by the scoped Memory API."""

    def put(self, record: Record) -> None: ...

    def transaction(self) -> ContextManager[None]:
        """Group writes atomically, including inside an existing transaction."""
        ...

    def append_revision(self, record: Record, *, expected_revision: int | None = None) -> Record: ...

    def revisions(self, ref: str, private: str | None, *, until: str = "9999-12-31",
                  revision: int | None = None) -> Iterable[Record]:
        """Yield visible revisions newest first, optionally selecting one revision."""
        ...

    def concepts(self, private: str | None, *, until: str = "9999-12-31",
                 history: bool = False, superseded_only: bool = False) -> Iterable[Record]:
        """Yield the latest visible revision of each concept in the requested date range."""
        ...

    def evidence(self, source: str) -> Sequence[str]: ...

    def conflict(self, record: Record, /) -> bool: ...

    def states(self, private: str | None, topic: str | None = None, until: str = "9999-12-31",
               history: bool = False) -> Iterable[Record]: ...

    def candidates(self, query: str, terms: set[str], private: str | None, until: str,
                   history: bool, kind: str | tuple[str, ...] | None,
                   semantic: bool) -> Mapping[str, Sequence[float]]:
        """Return visible candidate IDs with (lexical, semantic) scores."""
        ...

    def has_retired_evidence(self, ref: str) -> bool: ...

    def remember(self, data: dict[str, Any]) -> str: ...

    def remember_retrieval(self, conversation_id: str, turn_id: str, timestamp: str,
                           prompt: str, direct: Sequence[str]) -> str: ...

    def remember_fetch(self, key: str, event: dict[str, Any]) -> None: ...

    def remember_expansion(self, key: str, expansion: dict[str, Any]) -> None: ...


class DistillationStore(MemoryStore, Protocol):
    def prune_link(self, a: str, b: str, observations: Iterable[str], day: str) -> None: ...

    def distillation_marked(self, digest: str) -> bool: ...

    def mark_distillation(self, digest: str) -> None: ...


class ConsolidationStore(MemoryStore, Protocol):
    def pending_passages(self, *, private_topic: str | None = None,
                         limit: int = 20) -> Sequence[Record]: ...

    def states_on(self, identity: str, date: str) -> Iterable[Record]: ...

    def claim_consolidation(self, ref: str) -> bool:
        """Mark a passage in the active transaction. Return false if already claimed."""
        ...


class SnapshotStore(RecordLookup, Protocol):
    def ingest(self, content: str, *, title: str, date: str, media: str, fidelity: str,
               author: str, origin: str = "", people: Sequence[str] = (),
               topics: Sequence[str] = (), private_topic: str | None = None,
               replaces: str | None = None, turns: Sequence[Turn] | None = None) -> str: ...


class ConversationStore(SnapshotStore, Protocol):
    def source_refs_by_origin(self, prefix: str, *, private_topic: str | None = None
                              ) -> Mapping[str, str]: ...


class ExternalIndexStore(Protocol):
    def index_external(self, source: ExternalSource, revision: str, units: Iterable[ExternalUnit],
                       *, title: str, date: str, author: str, fidelity: str,
                       private_topic: str | None = None, media: str | None = None,
                       people: Sequence[str] = (), topics: Sequence[str] = (), replace: bool = False,
                       removed: Iterable[str] = (), expected_revision: str | None = None) -> str: ...

    def retire_external(self, source: ExternalSource, *, private_topic: str | None = None,
                        expected_revision: str | None = None) -> bool: ...

    def remove_external(self, source: ExternalSource, *, private_topic: str | None = None,
                        expected_revision: str | None = None) -> dict[str, list[str]] | None: ...
