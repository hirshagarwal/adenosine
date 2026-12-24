"""Derive L2 clusters from repeated, explicitly helpful L3 passage pairs."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from itertools import combinations
from math import fsum, isfinite

from .records import Record


@dataclass(frozen=True)
class AssociationPolicy:
    min_support: float = 1.25
    half_life_days: float = 90

    def __post_init__(self):
        if not isfinite(self.min_support) or self.min_support <= 1:
            raise ValueError("Pair support must exceed one request")
        if not isfinite(self.half_life_days) or self.half_life_days <= 0:
            raise ValueError("Expected a positive half-life")

    def weight(self, when, now):
        age = (date.fromisoformat(now) - date.fromisoformat(when)).days
        return 0.5 ** (age / self.half_life_days) if age >= 0 else 0.0


@dataclass(frozen=True)
class Cluster:
    """A connected set of passages. Only directly reinforced edges imply co-use."""
    passages: tuple[Record, ...]
    uses: tuple[str, ...]
    strength: float
    last_activated: str

    @property
    def members(self):
        return tuple(p.ref for p in self.passages)

    @property
    def ref(self):
        # The same membership resolves across restarts, rebuilds and reinforcement.
        key = "\0".join(self.members).encode()
        return "cluster:" + sha256(key).hexdigest()[:24]

    @property
    def topics(self):
        return tuple(dict.fromkeys(t for p in self.passages for t in p.topics))

    @property
    def title(self):
        labels = self.topics or tuple(dict.fromkeys(p.title for p in self.passages if p.title))
        return " / ".join(labels[:2])[:80] or "Related passages"

    def summary(self):
        return (f"[{self.ref}] {self.title} · {len(self.passages)} passages · "
                f"{len(self.uses)} uses · strength {self.strength:.2f}")

    def record(self):
        lines = [self.summary(), "Recent supporting requests: " + " ".join(self.uses[:3])]
        for p in self.passages:
            lines.append(f"[{p.ref}] {p.title} · {p.date or ''} · {' '.join(p.content.split())}")
        return Record(self.ref, "\n".join(lines), "cluster", title=self.title, topics=self.topics,
                      date=self.last_activated, author="system", evidence=self.members)


class Associations:
    """One date-bounded snapshot of public feedback, shared by links and L2."""
    def __init__(self, store, now, policy):
        self.store = store
        self.now = now
        self.policy = policy
        self.events = dict(store.uses(until=now))
        self.weights = {key: policy.weight(event["date"], now)
                        for key, event in self.events.items()}

    def pairs(self, target=None, *, include_weak=False):
        """Yield direct co-use support and proofs, optionally including links still forming."""
        proofs = defaultdict(list)
        for use, event in self.events.items():
            refs = sorted(set(event["helpful"]))
            if target is not None and target not in refs:
                continue
            for pair in combinations(refs, 2):
                if target is None or target in pair:
                    proofs[pair].append(use)
        for pair, uses in proofs.items():
            strength = fsum(self.weights[u] for u in uses)
            if include_weak or strength >= self.policy.min_support:
                yield pair, strength, uses

    def related(self, ref):
        """Direct neighbors can be any stable public record, including authored states."""
        neighbors = []
        for (a, b), strength, uses in self.pairs(ref):
            other = b if ref == a else a
            if self.store.is_current(other, self.now):
                neighbors.append((-strength, other, uses[:3]))
        return [(other, uses) for _, other, uses in sorted(neighbors)[:5]]

    def clusters(self) -> list[Cluster]:
        # Filter before traversal so a replaced or private passage cannot bridge groups.
        eligible = {}
        graph = defaultdict(dict)
        for (a, b), _, uses in self.pairs():
            for ref in (a, b):
                if ref not in eligible:
                    r = self.store.get(ref)
                    eligible[ref] = (r if r and r.kind == "passage" and not r.private_topic
                                     and self.store.is_current(ref, self.now) else None)
            if eligible[a] and eligible[b]:
                graph[a][b] = graph[b][a] = uses

        groups = []
        visited = set()
        for root in graph:
            if root in visited:
                continue
            pending, members, proofs = [root], set(), set()
            while pending:
                ref = pending.pop()
                if ref in visited:
                    continue
                visited.add(ref)
                members.add(ref)
                for neighbor, uses in graph[ref].items():
                    proofs.update(uses)
                    if neighbor not in visited:
                        pending.append(neighbor)
            # Count a request once even when it supports several edges.
            uses = tuple(key for key in self.events if key in proofs)
            groups.append(Cluster(tuple(eligible[k] for k in sorted(members)), uses,
                                  fsum(self.weights[u] for u in uses), self.events[uses[0]]["date"]))
        groups.sort(key=lambda c: c.ref)
        groups.sort(key=lambda c: (c.strength, c.last_activated), reverse=True)
        return groups
