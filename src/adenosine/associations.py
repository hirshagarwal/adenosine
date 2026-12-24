"""Derive L2 groups from explicit feedback and independent cross-turn observations."""
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from itertools import combinations
from math import fsum, isfinite

from .records import Record
from .storage import AssociationStore


_RETRIEVAL_RANK_WEIGHTS = (1.0, .7, .4)
_RETRIEVAL_DISTANCE_WEIGHTS = (1.0, .7, .4)


@dataclass(frozen=True)
class AssociationPolicy:
    min_support: float = 1.25
    half_life_days: float = 90
    retrieval_min_support: float = .4

    def __post_init__(self):
        if not isfinite(self.min_support) or self.min_support <= 1:
            raise ValueError("Pair support must exceed one request")
        if not isfinite(self.half_life_days) or self.half_life_days <= 0:
            raise ValueError("Expected a positive half-life")
        if not isfinite(self.retrieval_min_support) or self.retrieval_min_support <= 0:
            raise ValueError("Expected positive retrieval support")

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
    retrievals: tuple[str, ...] = ()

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
        turns = f"{len(self.retrievals)} retrieval turns · " if self.retrievals else ""
        return (f"[{self.ref}] {self.title} · {len(self.passages)} passages · "
                f"{len(self.uses)} uses · {turns}strength {self.strength:.2f}")

    def record(self):
        lines = [self.summary()]
        if self.uses:
            lines.append("Recent supporting requests: " + " ".join(self.uses[:3]))
        if self.retrievals:
            lines.append("Cross-turn evidence: " + " ".join(self.retrievals[:4]))
        for p in self.passages:
            lines.append(f"[{p.ref}] {p.title} · {p.date or ''} · {' '.join(p.content.split())}")
        return Record(self.ref, "\n".join(lines), "cluster", title=self.title, topics=self.topics,
                      date=self.last_activated, author="system", evidence=self.members)


class Associations:
    """One date-bounded snapshot of public feedback, shared by links and L2."""
    def __init__(self, store: AssociationStore, now, policy, *, exclude_turn=None):
        self.store = store
        self.now = now
        self.policy = policy
        self.pruned = defaultdict(set)
        for a, b, observation in store.pruned_links(now):
            self.pruned[a, b].add(observation)
        self.events = dict(store.uses(until=now))
        self.weights = {key: policy.weight(event["date"], now)
                        for key, event in self.events.items()}
        self.turns = {key: event for key, event in store.retrievals(until=now, include_prompt=False)
                      if (event["conversation_id"], event["turn_id"]) != exclude_turn}
        self.turn_weights = {key: policy.weight(event["timestamp"][:10], now)
                             for key, event in self.turns.items()}

    def pairs(self, target=None, *, include_weak=False):
        """Yield direct co-use support and proofs, optionally including links still forming."""
        proofs = defaultdict(list)
        for use, event in self.events.items():
            refs = sorted(set(event["helpful"]))
            if target is not None and target not in refs:
                continue
            for pair in combinations(refs, 2):
                if (target is None or target in pair) and use not in self.pruned.get(pair, ()):
                    proofs[pair].append(use)
        for pair, uses in proofs.items():
            strength = fsum(self.weights[u] for u in uses)
            if include_weak or strength >= self.policy.min_support:
                yield pair, strength, uses

    def retrieval_pairs(self, target=None, *, include_weak=False):
        """Yield rank- and distance-weighted links, dated to the later turn."""
        max_distance = len(_RETRIEVAL_DISTANCE_WEIGHTS)
        windows = defaultdict(lambda: deque(maxlen=max_distance))
        proofs = defaultdict(list)
        for key, event in self.turns.items():
            recent = windows[event["conversation_id"]]
            position = event["position"]
            ranked = tuple(zip(event["direct"], _RETRIEVAL_RANK_WEIGHTS))
            for previous, earlier_position, earlier_ranked in recent:
                # Forgotten events leave gaps, never new links.
                distance = position - earlier_position
                if distance > max_distance:
                    continue
                pairs = {}
                for a, earlier_weight in earlier_ranked:
                    for b, weight in ranked:
                        if a == b or (target is not None and target not in (a, b)):
                            continue
                        pair = tuple(sorted((a, b)))
                        # The same passages can appear in both orders across these turns.
                        pairs[pair] = max(pairs.get(pair, 0), earlier_weight * weight)
                distance_weight = _RETRIEVAL_DISTANCE_WEIGHTS[distance - 1]
                age_weight = self.turn_weights[key]
                for pair, rank_weight in pairs.items():
                    if key in self.pruned.get(pair, ()):
                        continue
                    proofs[pair].append((previous, key, rank_weight * distance_weight * age_weight))
            recent.append((key, position, ranked))
        for pair, observations in proofs.items():
            support = fsum(weight for _, _, weight in observations)
            if include_weak or support >= self.policy.retrieval_min_support:
                refs = dict.fromkeys(ref for previous, key, _ in reversed(observations)
                                     for ref in (key, previous))
                yield pair, support, list(refs)

    def _edges(self, target=None):
        # Apply thresholds independently. Prefer confirmed feedback for shared links.
        confirmed = set()
        for pair, strength, uses in self.pairs(target):
            confirmed.add(pair)
            yield pair, strength, uses
        for pair, support, turns in self.retrieval_pairs(target):
            if pair not in confirmed:
                yield pair, .5 * support, turns

    def related(self, ref):
        """Direct neighbors can be any stable public record, including authored states."""
        neighbors = []
        if not self.store.is_current(ref, self.now):
            return []
        for (a, b), strength, uses in self._edges(ref):
            other = b if ref == a else a
            if self.store.is_current(other, self.now):
                neighbors.append((-strength, other, uses[:3]))
        return [(other, uses) for _, other, uses in sorted(neighbors)[:5]]

    def clusters(self) -> list[Cluster]:
        # Filter before traversal so a replaced or private passage cannot bridge groups.
        eligible = {}
        graph = defaultdict(dict)
        for (a, b), _, uses in self._edges():
            for ref in (a, b):
                if ref not in eligible:
                    r = self.store.get(ref)
                    eligible[ref] = (r if r and r.kind == "passage" and not r.private_topic
                                     and self.store.is_current(ref, self.now) else None)
            if eligible[a] and eligible[b]:
                graph[a][b] = graph[b][a] = uses

        groups = []
        turn_order = {key: index for index, key in enumerate(self.turns)}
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
            turns = tuple(sorted((key for key in proofs if key in turn_order),
                                 key=turn_order.get, reverse=True))
            # Two turns give half the weight of one helpful request.
            strength = fsum(self.weights[u] for u in uses) + .25 * fsum(self.turn_weights[t] for t in turns)
            dates = [self.events[u]["date"] for u in uses]
            dates.extend(self.turns[t]["timestamp"][:10] for t in turns)
            groups.append(Cluster(tuple(eligible[k] for k in sorted(members)), uses,
                                  strength, max(dates), turns))
        groups.sort(key=lambda c: c.ref)
        groups.sort(key=lambda c: (c.strength, c.last_activated), reverse=True)
        return groups
