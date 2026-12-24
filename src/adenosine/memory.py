"""The only agent operations are read, write and search."""
from dataclasses import replace
from datetime import datetime, timezone
from itertools import zip_longest
import json
import re

from .associations import AssociationPolicy, Associations, Cluster
from .records import Page, Record, day, identifier, label, page, strings, today
from .stores import SQLiteStore, metadata


def estimate_tokens(text: str) -> int:
    return (len(text.encode("utf-8")) + 3) // 4


def _terms(text):
    return set(re.findall(r"[^\W_]+", text.casefold()))


def _excerpt(record, terms):
    text = record.content
    if len(text) <= 320:
        return page(record)
    # Center a bounded exact slice on a dense matching window.
    best = max(range(0, len(text), 160),
               key=lambda i: len(terms & _terms(text[i:i+320])))
    return page(record, best, 320)


class Memory:
    """The host, never the tool caller, selects privacy scope and note authority."""

    def __init__(self, store: SQLiteStore, *, private_topic=None, approved_note=None,
                 count_tokens=estimate_tokens, author="local-agent", clock=today,
                 association_policy=AssociationPolicy()):
        self._store = store
        self._topic = label(private_topic) if private_topic is not None else None
        self._approved = approved_note
        self._count = count_tokens
        self._author = label(author)
        self._clock = clock
        self._policy = association_policy

    def _get(self, ref):
        r = self._store.get(ref)
        if r is None or r.private_topic not in (None, self._topic):
            raise KeyError(ref)
        return r

    def _flags(self, record, until):
        flags = []
        if not self._store.is_current(record.ref, until):
            flags.append("historical")
        if record.kind == "state":
            if self._store.conflict(record):
                flags.append("conflict")
            if not any(self._get(e).quotable for e in record.evidence):
                flags.append("unconfirmed")
        if any(not self._store.is_current(e, until) for e in record.evidence):
            flags.append("stale")
        if record.kind == "context":
            for ref in record.evidence:
                target = self._get(ref)
                if target.kind == "state" and set(self._flags(target, until).flags) & {"conflict", "stale", "disputed"}:
                    flags.append("stale")
                    break
        if record.kind == "state" and record.evidence:
            # Flag direct weekday mismatches for inspection. General agreement
            # between free text and an original still requires an agent to check.
            weekdays = set("monday tuesday wednesday thursday friday saturday sunday".split())
            claim = _terms(record.content) & weekdays
            cited = _terms(" ".join(self._get(e).content for e in record.evidence)) & weekdays
            if claim and cited and not claim.intersection(cited):
                flags.append("disputed")
        return replace(record, flags=tuple(flags))

    def _associations(self, as_of=None):
        return Associations(self._store, day(as_of) if as_of else self._clock(), self._policy)

    def clusters(self, *, as_of=None) -> list[Cluster]:
        """Return promoted L3 groups ranked by decayed support."""
        return self._associations(as_of).clusters()

    def _layer_two(self, as_of, until, history):
        lines = [group.summary() for group in self.clusters(as_of=as_of)]
        seen = set()
        for state in self._store.states(self._topic, until=until, history=history):
            topic = state.topics[0]
            if topic.casefold() not in seen:
                seen.add(topic.casefold())
                lines.append(f"[topic:{topic}] " + self._line(state, until, short=True))
        return Record("L2", "\n".join(lines), "directory", author="system",
                      private_topic=self._topic)

    def _line(self, r, until, short=False):
        r = self._flags(r, until)
        note = " ".join(r.content.split())
        if short and len(note) > 115:
            note = note[:112] + "…"
        flags = f" ({', '.join(r.flags)})" if r.flags else ""
        links = "" if short else " ".join(f"[{e}]" for e in r.evidence)
        return f"{r.date} · {r.item} · {r.fact} — {note}{flags} [{r.ref}] {links}".strip()

    def _context(self):
        r = self._store.get("L1") or Record("L1", "", "context", author="system")
        if r.evidence:
            r = self._flags(r, "9999-12-31")
            if "stale" in r.flags:
                r = replace(r, content="Linked context changed. Check the referenced records.")
        # Keep focus text separate so agents cannot accidentally save generated lines.
        if self._count(r.content) > 500 or len(r.content) > 4000:
            raise ValueError("Stored focus exceeds this client's L1 budget")
        associations = self._associations()
        groups = (group.summary() for group in associations.clusters())
        topics = self._topic_lines(associations)
        lines = []
        for pair in zip_longest(groups, topics):
            for line in pair:
                if not line:
                    continue
                combined = "\n".join([r.content, *lines, line])
                if len(combined) <= 4000 and self._count(combined) <= 500:
                    lines.append(line)
                    if len(lines) == 10:
                        return r, tuple(lines)
        return r, tuple(lines)

    def _topic_lines(self, associations):
        seen, hints = set(), {}
        for use, event in associations.events.items():
            if associations.weights[use] < .5:
                continue
            for ref in event["helpful"]:
                if ref not in hints:
                    hints[ref] = use
        for n, state in enumerate(self._store.states(None)):
            if n >= 500:
                break
            topic = state.topics[0]
            if topic.casefold() in seen:
                continue
            seen.add(topic.casefold())
            line = f"[topic:{topic}] " + self._line(state, "9999-12-31", True)
            use = next((hints[k] for k in (state.ref, *state.evidence) if k in hints), None)
            if use:
                line += f" · helped [{use}]"
            yield line

    def _topic_view(self, name, until, history, as_of):
        states = list(self._store.states(self._topic, name, until, history))
        cited = {ref for state in states for ref in state.evidence}
        lines = [group.summary() for group in self.clusters(as_of=as_of)
                 if any(t.casefold() == name.casefold() for t in group.topics)
                 or cited.intersection(group.members)]
        if not states and not lines:
            raise KeyError(name)
        if len(states) > 12:
            states.sort(key=lambda r: r.item.casefold())
        current_item = None
        for r in states:
            if len(states) > 12 and current_item != r.item:
                current_item = r.item
                lines.append(f"## {current_item}")
            lines.append(self._line(r, until))
        return Record("topic:"+name, "\n".join(lines), "topic", author="system",
                      topics=(name,), private_topic=self._topic)

    def read(self, ref="L1", *, offset=0, as_of=None, history=False):
        """Open L1, the L2 directory, a cluster, a topic, usage, links or an exact ID."""
        until = day(as_of) if as_of else "9999-12-31"
        label(ref, 256)
        if ref == "L1":
            if as_of or history:
                raise ValueError("L1 is ephemeral. Request a topic or search by date.")
            record, lines = self._context()
            return replace(page(record, offset), directory=lines)
        if ref == "L2":
            record = self._layer_two(as_of, until, history)
        elif ref.startswith("cluster:"):
            group = next((g for g in self.clusters(as_of=as_of) if g.ref == ref), None)
            if group is None:
                raise KeyError(ref)
            record = group.record()
        elif ref.startswith("topic:"):
            record = self._topic_view(label(ref[6:]), until, history, as_of)
        elif ref.startswith("use:"):
            row = next(self._store.uses(ref, until=until), None)
            if not row:
                raise KeyError(ref)
            event = row[1]
            record = Record(ref, json.dumps(event, ensure_ascii=False), "use",
                            date=event["date"], author=event["author"])
        elif ref.startswith("links:"):
            item = self._get(ref[6:])
            links = self._associations(as_of).related(item.ref) if not item.private_topic else []
            record = Record(ref, json.dumps(links), "connections", author="system")
        else:
            record = self._get(ref)
            if as_of and record.date and record.date > until:
                raise KeyError(ref)
            record = self._flags(record, until)
        return page(record, offset)

    def record_retrieval(self, conversation_id, turn_id, prompt, direct):
        """Host-only capture of one turn's direct public L3 hits, before expansion."""
        if self._topic:
            raise PermissionError("Private requests cannot be recorded")
        conversation_id, turn_id = label(conversation_id, 256), label(turn_id, 256)
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Expected the original prompt")
        direct = strings(direct, 20)
        when = day(self._clock())
        for ref in direct:
            if self._get(ref).kind != "passage" or not self._store.is_current(ref, when):
                raise ValueError("Expected current public passages")
        timestamp = when + "T" + datetime.now(timezone.utc).timetz().isoformat(timespec="microseconds")
        return self._store._remember_retrieval(conversation_id, turn_id, timestamp, prompt, direct)

    def _record_use(self, content, looked_up, helpful):
        if self._topic:
            raise PermissionError("Private requests cannot be recorded")
        question = label(content, 1000)
        looked_up, helpful = strings(looked_up, 40), strings(helpful, 12)
        if not set(helpful).issubset(looked_up):
            raise ValueError("Only opened results can be marked helpful")
        for target in looked_up:
            if target == "L2" or target.startswith("cluster:"):
                raise ValueError("Record the individual passages you opened in the group")
            r = self._get(target)
            if r.kind in ("context", "note") or r.private_topic:
                raise ValueError("Use stable public references only")
        return self._store.remember({"question": question, "date": self._clock(),
                                     "looked_up": looked_up, "helpful": helpful,
                                     "author": self._author})

    def write(self, ref, content, *, topic=None, item=None, fact=None, date=None,
              evidence=(), looked_up=(), helpful=()):
        """L1, state, use, or a single host-approved durable note."""
        label(ref)
        if not isinstance(content, str):
            raise TypeError("Expected text")
        if ref == "use":
            return self._record_use(content, looked_up, helpful)
        evidence = strings(evidence)
        when = day(date or self._clock())
        if ref == "L1":
            if self._topic:
                raise PermissionError("Use a public session for shared context")
            if len(content) > 4000 or self._count(content) > 500:
                raise ValueError("Shorten L1 to 500 tokens and 4000 characters")
            linked = list(evidence)
            for key in re.findall(r"\[([^\]\r\n]{1,120})\]", content):
                if self._store.get(key) or key.startswith(("ev:", "src:", "state:")):
                    linked.append(key)
            evidence = strings(tuple(dict.fromkeys(linked)))
            for key in evidence:
                if self._get(key).kind in ("context", "note"):
                    raise ValueError("Link to stable records")
            record = Record("L1", content, "context", date=when, author=self._author,
                            fidelity="model", evidence=evidence)
        elif ref == "L2" or ref.startswith("cluster:"):
            raise PermissionError("L2 and cluster views are generated from evidence and feedback")
        elif ref == "state":
            if not evidence and self._approved != "state":
                raise PermissionError("An uncited line needs explicit approval")
            for key in evidence:
                passage = self._get(key)
                if passage.kind not in ("passage", "source", "summary"):
                    raise ValueError("Cite an original or passage")
                if passage.date and passage.date > when:
                    raise ValueError("Evidence postdates this statement")
            record = Record(identifier("state"), label(content, 600), "state",
                            date=when, author=self._author, private_topic=self._topic,
                            fidelity="model", topics=(label(topic),), item=label(item),
                            fact=label(fact), evidence=evidence)
        else:
            if ref != self._approved or ref.startswith(("state:", "topic:", "links:", "use:", "retrieval:", "ev:", "src:")):
                raise PermissionError("Request explicit approval for this note")
            old = self._store.get(ref)
            if old and (old.kind != "note" or old.private_topic != self._topic):
                raise PermissionError("Target is read-only in this session")
            for key in evidence:
                self._get(key)
            record = Record(ref, content, "note", date=when, private_topic=self._topic,
                            author=self._author, fidelity="model", evidence=evidence)
        self._store.put(record)
        if ref == self._approved:
            self._approved = None
        return record.ref

    def _suggest(self, query, direct):
        terms = _terms(query)
        options = []
        now = self._clock()
        for key, event in self._store.uses(until=now):
            other = _terms(event["question"])
            similarity = len(terms & other) / max(len(terms | other), 1)
            strength = similarity * self._policy.weight(event["date"], now)
            if strength < .50:
                continue
            for ref in event["helpful"]:
                if ref in direct or not self._store.is_current(ref):
                    continue
                r = self._flags(self._get(ref), "9999-12-31")
                if r.private_topic or set(r.flags) & {"stale", "disputed", "conflict"}:
                    continue
                options.append((strength, key, r))
        if not options:
            return None
        _, key, record = max(options, key=lambda option: option[0])
        return replace(_excerpt(record, terms),
                       reason=f"Marked helpful for a similar request on {self.read(key).record.date} [{key}]")

    def _cluster_search(self, query, terms, limit, as_of):
        # Keep feedback out of the normal document ranking. Search members, never questions.
        matches = []
        for group in self.clusters(as_of=as_of):
            if query == group.ref:
                return [_excerpt(group.record(), terms)]
            if query.startswith("cluster:"):
                continue
            words = set()
            for passage in group.passages:
                words.update(_terms(passage.content + " " + metadata(passage)))
            overlap = len(words & terms)
            if overlap:
                matches.append((overlap, group))
        matches.sort(key=lambda match: match[0], reverse=True)
        return [_excerpt(group.record(), terms) for _, group in matches[:limit]]

    @staticmethod
    def _score_parts(query, terms, record, hit, lexical, similarity):
        """Weighted ranking components for one candidate. The score is their sum, in order."""
        body = hit.record.content.casefold()
        return {
            "coverage": len(terms & _terms(body + " " + metadata(record))) / max(1, len(terms)),
            "lexical": .30 * lexical,
            "semantic": .90 * similarity,
            "phrase": .40 * (query.casefold() in body),
            "original": .12 * (record.kind in ("passage", "source")),
            "verbatim": .12 * record.quotable,
            "state": .08 * (record.kind == "state"),
        }

    def search(self, query, limit=5, *, as_of=None, history=False, kind=None,
               semantic=True, suggest=True, conversation_id=None, turn_id=None, prompt=None):
        """Return at most limit direct hits, then at most one explained suggestion."""
        def capture(hits):
            if (conversation_id is not None and turn_id is not None and not self._topic
                    and not history and not as_of):
                direct = [hit.record.ref for hit in hits if hit.record.kind == "passage"
                          and self._store.is_current(hit.record.ref, self._clock())]
                self.record_retrieval(conversation_id, turn_id, original, direct)

        original = query if prompt is None else prompt
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("Expected a limit from 1 to 20")
        if kind not in (None, "cluster", "state", "note", "passage", "source", "summary"):
            raise ValueError("Unknown record type")
        query = label(query, 500)
        until = day(as_of) if as_of else "9999-12-31"
        terms = _terms(query)
        stop = {"a", "an", "and", "the", "is", "are", "my", "i", "was", "do", "did",
                "where", "what", "when", "which", "of", "in", "to", "at", "for", "can"}
        terms = terms - stop or terms
        if len(terms) > 50:
            raise ValueError("Shorten query to 50 terms")
        if kind == "cluster" or (kind is None and query.startswith("cluster:")):
            return self._cluster_search(query, terms, limit, as_of)
        # Stable IDs resolve directly, including intentionally historical references.
        exact = self._store.get(query)
        if (exact and exact.kind != "context" and exact.private_topic in (None, self._topic)
                and (not kind or kind == exact.kind) and (exact.date or "") <= until):
            result = [_excerpt(self._flags(exact, until), terms)]
            capture(result)
            return result
        scores = self._store.candidates(query, terms, self._topic, until, history, kind, semantic)
        ranking = []
        for ref, (lexical, similarity) in scores.items():
            record = self._get(ref)
            hit = _excerpt(record, terms)
            parts = self._score_parts(query, terms, record, hit, lexical, similarity)
            ranking.append((sum(parts.values()), record.date or "", ref, hit))
        ranking.sort(key=lambda hit: hit[2])
        ranking.sort(key=lambda hit: hit[:2], reverse=True)
        result = [replace(hit, record=self._flags(hit.record, until))
                  for _, _, _, hit in ranking[:limit]]
        capture(result)
        if suggest and not (self._topic or history or as_of or kind):
            extra = self._suggest(query, {p.record.ref for p in result})
            if extra:
                result.append(extra)
        return result
