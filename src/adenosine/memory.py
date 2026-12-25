"""Scoped access to local memory and its conversation evidence."""
from dataclasses import replace
from datetime import datetime, timezone
from itertools import zip_longest
import json
import re

from .associations import AssociationPolicy, Associations, Cluster
from .records import (ExternalExpansion, ExternalUnit, FetchResult, Page, Record,
                      day, identifier, label, metadata, page, strings, today)
from .storage import MemoryStore

_LATEST = "9999-12-31"
_CONCEPT_LIMIT = 100_000


def estimate_tokens(text: str) -> int:
    return (len(text.encode("utf-8")) + 3) // 4


def _terms(text):
    return set(re.findall(r"[^\W_]+", text.casefold()))


def _keywords(text):
    terms = _terms(text)
    stop = {"a", "an", "and", "the", "is", "are", "my", "i", "was", "do", "did",
            "where", "what", "when", "which", "of", "in", "to", "at", "for", "can", "about", "me", "how", "does", "with", "we", "our", "on", "it",
            "tell", "please", "remind", "you", "know"}
    return terms - stop or terms


def _timestamp(when):
    return when + "T" + datetime.now(timezone.utc).timetz().isoformat(timespec="microseconds")


def _excerpt(record, terms):
    text = record.content
    if len(text) <= 320:
        return page(record)
    # Center a bounded exact slice on a dense matching window.
    best = max(range(0, len(text), 160),
               key=lambda i: len(terms & _terms(text[i:i+320])))
    return page(record, best, 320)


def _search_page(record, terms):
    if not record.turns and record.kind != "concept":
        return _excerpt(record, terms)
    size = 4000
    if len(record.content) <= size:
        return page(record)
    match = _excerpt(record, terms)
    start = max(0, min(match.offset - 320, len(record.content) - size))
    return replace(page(record, start, size), opening=record.content[:min(start, 320)])


def _fetch_page(record, terms, allowance, count):
    """Keep a contiguous source slice around the densest match."""
    text = record.content
    # Leave budget unused when the relevant context fits in a short excerpt.
    size = 1600
    if len(text) <= size and count(text) <= allowance:
        return page(record)
    window = _excerpt(record, terms)
    anchor = window.offset + next((m.start() for m in re.finditer(r"[^\W_]+", window.record.content)
                                   if m.group().casefold() in terms), 0)
    # Start at the matching sentence when possible. Long unbroken turns
    # still need a bounded fallback that includes the match.
    boundary = r"(?<=[.!?])\s+|\n+"
    start = max((m.end() for m in re.finditer(boundary, text[:anchor])), default=0)
    if anchor - start >= size or count(text[start:anchor + 1]) > allowance:
        start = anchor
    low, high = 0, min(size, len(text) - start)
    while low < high:
        middle = (low + high + 1) // 2
        if count(text[start:start + middle]) <= allowance:
            low = middle
        else:
            high = middle - 1
    if not low:
        return None
    end = start + low
    if end < len(text):
        ends = [start + m.start() for m in re.finditer(boundary, text[start:end + 1])
                if start + m.start() > anchor]
        if ends and ends[-1] - start >= min(200, low // 2) and count(text[start:ends[-1]]) <= allowance:
            end = ends[-1]
    return page(record, start, end - start)


class Memory:
    """The host, never the tool caller, selects privacy scope and note authority."""

    def __init__(self, store: MemoryStore, *, private_topic=None, approved_note=None,
                 count_tokens=estimate_tokens, author="local-agent", clock=today,
                 association_policy=AssociationPolicy(), external_adapters=None,
                 l1_token_budget=500, l1_character_budget=4000):
        if any(type(budget) is not int or budget < 1 for budget in (l1_token_budget, l1_character_budget)):
            raise ValueError("Expected positive L1 budgets")
        self._store = store
        self._topic = label(private_topic) if private_topic is not None else None
        self._approved = approved_note
        self._count = count_tokens
        self._author = label(author)
        self._clock = clock
        self._policy = association_policy
        self._adapters = dict(external_adapters or {})
        self._l1_tokens = l1_token_budget
        self._l1_characters = l1_character_budget

    def _get(self, ref):
        r = self._store.get(ref)
        if r is None or r.private_topic not in (None, self._topic):
            raise KeyError(ref)
        return r

    def _flags(self, record, until):
        flags = []
        current = self._revision_at(record.ref, until) if record.revision else None
        if (record.revision and (current is None or current.revision != record.revision)) or (
                not record.revision and not self._store.is_current(record.ref, until)):
            flags.append("historical")
        if record.retired:
            flags.append("retired")
        visible = [r for ref in record.evidence if (r := self._store.get(ref))
                   and r.private_topic in (None, record.private_topic)]
        if record.kind == "state":
            if self._store.conflict(record):
                flags.append("conflict")
        if record.kind in ("state", "concept") and not any(r.quotable for r in visible):
            flags.append("unconfirmed")
        if (len(visible) != len(record.evidence)
                or any(not self._store.is_current(r.ref, until) for r in visible)):
            flags.append("stale")
        if record.kind == "context":
            for target in visible:
                if (target.kind in ("state", "concept")
                        and set(self._flags(target, until).flags) & {"conflict", "stale", "disputed"}
                        and "stale" not in flags):
                    flags.append("stale")
                    break
        if record.kind == "state" and record.evidence:
            # Flag direct weekday mismatches for inspection. General agreement
            # between free text and an original still requires an agent to check.
            weekdays = set("monday tuesday wednesday thursday friday saturday sunday".split())
            claim = _terms(record.content) & weekdays
            cited = _terms(" ".join(r.content for r in visible)) & weekdays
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
        lines.extend(self._concept_lines(self._topic, until, history))
        seen = set()
        for state in self._store.states(self._topic, until=until, history=history):
            topic = state.topics[0]
            if topic.casefold() not in seen:
                seen.add(topic.casefold())
                lines.append(f"[topic:{topic}] " + self._line(state, until, short=True))
        return Record("L2", "\n".join(lines), "directory", author="system",
                      private_topic=self._topic)

    def _concept_lines(self, private, until, history=False):
        for record in self._store.concepts(private, until=until, history=history):
            flags = self._flags(record, until).flags
            status = f" ({', '.join(flags)})" if flags else ""
            yield f"[{record.ref}] {record.title}{status}"

    def _line(self, r, until, short=False):
        r = self._flags(r, until)
        note = " ".join(r.content.split())
        if short and len(note) > 115:
            note = note[:112] + "…"
        flags = f" ({', '.join(r.flags)})" if r.flags else ""
        links = "" if short else " ".join(f"[{e}]" for e in r.evidence)
        return f"{r.date} · {r.item} · {r.fact} — {note}{flags} [{r.ref}] {links}".strip()

    def _within_l1_budget(self, content):
        return len(content) <= self._l1_characters and self._count(content) <= self._l1_tokens

    def _context(self):
        r = self._store.get("L1") or Record("L1", "", "context", author="system")
        if r.evidence:
            r = self._flags(r, _LATEST)
            if "stale" in r.flags:
                r = replace(r, content="Linked context changed. Check the referenced records.")
        # Keep focus text separate so agents cannot accidentally save generated lines.
        if not self._within_l1_budget(r.content):
            raise ValueError("Stored focus exceeds this client's L1 budget")
        associations = self._associations()
        groups = (group.summary() for group in associations.clusters())
        topics = self._topic_lines(associations)
        lines = []
        for pair in zip_longest(groups, topics, self._concept_lines(None, _LATEST)):
            for line in pair:
                if not line:
                    continue
                combined = "\n".join([r.content, *lines, line])
                if self._within_l1_budget(combined):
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
        until = day(as_of) if as_of else _LATEST
        label(ref, 256)
        if ref == "L1":
            if as_of or history:
                record = self._revision_at(ref, until)
                if record is None:
                    raise KeyError(ref)
                return page(self._flags(record, until), offset)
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
            if record.kind == "concept":
                record = self._revision_at(ref, until)
                if record is None or (record.retired and not history):
                    raise KeyError(ref)
            if as_of and record.date and record.date > until:
                raise KeyError(ref)
            record = self._flags(record, until)
        return page(record, offset)

    def _revision_at(self, ref, until):
        if until == _LATEST:
            return self._store.get(ref)
        return next(iter(self._store.revisions(ref, self._topic, until=until)), None)

    def revision_history(self, ref):
        """Return retained revisions newest first, within the session's scope."""
        label(ref, 256)
        records = tuple(self._store.revisions(ref, self._topic))
        if not records:
            raise KeyError(ref)
        return tuple(self._flags(record, _LATEST) for record in records)

    def read_revision(self, ref, revision, *, offset=0):
        """Open an exact retained revision, including retired concepts."""
        record = self._get_revision(ref, revision)
        return page(self._flags(record, _LATEST), offset)

    def _get_revision(self, ref, revision):
        label(ref, 256)
        if type(revision) is not int or revision < 1:
            raise ValueError("Expected a positive revision")
        record = next(iter(self._store.revisions(ref, self._topic, revision=revision)), None)
        if record is None:
            raise KeyError(ref)
        return record

    def expand(self, exchange_id, before=2, after=2, *, fetch_id=None) -> list[Page]:
        """Read the anchor and adjacent exchanges from the same source revision."""
        if any(type(count) is not int or count < 0 for count in (before, after)):
            raise ValueError("Expected nonnegative exchange counts")
        anchor = self._get(label(exchange_id, 256))
        if anchor.kind != "passage" or not anchor.turns or not anchor.source:
            raise ValueError("Expected a conversation exchange ID")
        if anchor.external:
            records = self._external_window(anchor, before, after)
        else:
            records = self._managed_window(anchor, before, after)
        pages = [page(self._flags(record, "9999-12-31")) for record in records]
        if fetch_id is not None and not self._topic:
            now = day(self._clock())
            if any(not self._store.is_current(r.ref, now) for r in records):
                raise ValueError("Cannot record a historical expansion")
            self._store.remember_expansion(label(fetch_id, 256), dict(
                anchor=anchor.ref, before=before, after=after, timestamp=_timestamp(now),
                refs=[r.ref for r in records], tokens=sum(self._count(p.record.content) for p in pages)))
        return pages

    def _managed_window(self, anchor, before, after):
        seen = {anchor.ref}

        def walk(direction, count):
            current = anchor
            for _ in range(count):
                ref = getattr(current, direction)
                if not ref or ref in seen:
                    break
                current = self._store.get(ref)
                if (current is None or current.kind != "passage" or not current.turns
                        or current.source != anchor.source or current.private_topic != anchor.private_topic):
                    break
                seen.add(ref)
                yield current

        previous = list(walk("previous", before))
        return [*reversed(previous), anchor, *walk("following", after)]

    def _external_window(self, anchor, before, after):
        pointer = anchor.external
        source = pointer.source
        adapter = self._adapters.get((source.provider, source.source_type))
        if adapter is None:
            raise ValueError("No authorized reader for this external source")
        window = adapter.expand(pointer, private_topic=anchor.private_topic,
                                before=before, after=after)
        if (not isinstance(window, ExternalExpansion) or window.reference != pointer
                or window.private_topic != anchor.private_topic):
            raise ValueError("External revision or scope mismatch")

        # Reload after host I/O. Only return the exact indexed window, in order.
        refs = self._store.evidence(anchor.source)
        if anchor.ref not in refs:
            raise ValueError("External exchange changed during expansion")
        index = refs.index(anchor.ref)
        expected = refs[max(0, index - before):index + after + 1]
        if len(window.units) != len(expected):
            raise ValueError("Incomplete external window")
        records = []
        for ref, unit in zip(expected, window.units, strict=True):
            record = self._get(ref)
            if (not isinstance(unit, ExternalUnit) or record.source != anchor.source
                    or record.private_topic != anchor.private_topic or not record.turns
                    or record.external != replace(pointer, key=unit.key, locator=unit.locator)
                    or record.content != unit.content or record.turns != unit.turns):
                raise ValueError("External exchange differs from the index")
            records.append(record)
        return records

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
        timestamp = _timestamp(when)
        return self._store.remember_retrieval(conversation_id, turn_id, timestamp, prompt, direct)

    def _record_use(self, content, looked_up, helpful):
        if self._topic:
            raise PermissionError("Private requests cannot be recorded")
        question = label(content, 1000)
        looked_up = strings(looked_up, 40, label_maximum=256)
        helpful = strings(helpful, 12, label_maximum=256)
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

    def _write_context(self, content, when, evidence, expected_revision):
        if self._topic:
            raise PermissionError("Use a public session for shared context")
        if not self._within_l1_budget(content):
            raise ValueError(f"Shorten L1 to {self._l1_tokens} tokens and {self._l1_characters} characters")
        with self._store.transaction():
            linked = list(evidence)
            for key in re.findall(r"\[([^\]\r\n]{1,256})\]", content):
                if self._store.get(key) or key.startswith(("ev:", "src:", "state:")):
                    linked.append(key)
            links = strings(tuple(dict.fromkeys(linked)), label_maximum=256)
            for key in links:
                target = self._get(key)
                if target.kind in ("context", "note") or target.retired:
                    raise ValueError("Link to stable records")
            record = Record("L1", content, "context", date=when, author=self._author,
                            fidelity="model", evidence=links)
            self._store.append_revision(record, expected_revision=expected_revision)
        return record.ref

    def _source_evidence(self, evidence, when):
        for key in evidence:
            target = self._get(key)
            if target.kind == "source" and target.external:
                raise ValueError("Cite the indexed passage instead of external source metadata")
            if target.kind not in ("passage", "source", "summary"):
                raise ValueError("Cite an original or passage")
            if target.date and target.date > when:
                raise ValueError("Evidence postdates this statement")

    @staticmethod
    def _concept_ref(ref):
        if (label(ref, 256) != ref or ref in ("L1", "L2", "state", "use")
                or ref.startswith(("cluster:", "state:", "topic:", "links:", "use:",
                                   "retrieval:", "fetch:", "ev:", "src:"))):
            raise ValueError("Expected a nonreserved concept ID")
        return ref

    def write_concept(self, ref, title, content, *, evidence=(), date=None, expected_revision=None):
        """Create or edit a concept by stable ID in the session's exact scope."""
        ref = self._concept_ref(ref)
        title = label(title, 240)
        if not isinstance(content, str) or not content.strip() or len(content) > _CONCEPT_LIMIT:
            raise ValueError(f"Expected concept text of up to {_CONCEPT_LIMIT} characters")
        evidence = strings(evidence, label_maximum=256)
        when = day(date or self._clock())
        with self._store.transaction():
            current = self._store.get(ref)
            if current and (current.kind != "concept" or current.private_topic != self._topic):
                raise KeyError(ref)
            if current and current.retired:
                raise ValueError("Restore the retired concept before editing")
            self._source_evidence(evidence, when)
            record = Record(ref, content, "concept", date=when, private_topic=self._topic,
                            author=self._author, title=title, fidelity="model", evidence=evidence)
            record = self._store.append_revision(record, expected_revision=expected_revision)
        return self._flags(record, _LATEST)

    def retire_concept(self, ref, *, date=None, expected_revision=None):
        """Retire an active concept and retain its history."""
        self._concept_ref(ref)
        when = day(date or self._clock())
        with self._store.transaction():
            current = self._get(ref)
            if current.kind != "concept" or current.private_topic != self._topic:
                raise KeyError(ref)
            if current.retired:
                raise ValueError("Concept is already retired")
            record = replace(current, retired=True, date=when, author=self._author)
            record = self._store.append_revision(record, expected_revision=expected_revision)
        return self._flags(record, _LATEST)

    def restore_revision(self, ref, revision, *, date=None, expected_revision=None):
        """Append a previous snapshot as a new active revision."""
        when = day(date or self._clock())
        with self._store.transaction():
            saved = self._get_revision(ref, revision)
            if saved.kind == "context":
                if self._topic:
                    raise PermissionError("Use a public session for shared context")
                if not self._within_l1_budget(saved.content):
                    raise ValueError("Revision exceeds this client's L1 budget")
            elif saved.private_topic != self._topic:
                raise KeyError(ref)
            record = replace(saved, retired=None, date=when, author=self._author)
            record = self._store.append_revision(record, expected_revision=expected_revision)
        return self._flags(record, _LATEST)

    def write(self, ref, content, *, topic=None, item=None, fact=None, date=None,
              evidence=(), looked_up=(), helpful=(), expected_revision=None):
        """L1, state, use, or a single host-approved durable note."""
        label(ref)
        if not isinstance(content, str):
            raise TypeError("Expected text")
        if expected_revision is not None and ref != "L1":
            raise ValueError("Revision guards apply to L1 and concepts")
        if ref == "use":
            return self._record_use(content, looked_up, helpful)
        evidence = strings(evidence, label_maximum=256 if ref == "L1" else 120)
        when = day(date or self._clock())
        if ref == "L1":
            return self._write_context(content, when, evidence, expected_revision)
        elif ref == "L2" or ref.startswith("cluster:"):
            raise PermissionError("L2 and cluster views are generated from evidence and feedback")
        elif ref == "state":
            if not evidence and self._approved != "state":
                raise PermissionError("An uncited line needs explicit approval")
            self._source_evidence(evidence, when)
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
        return replace(_search_page(record, terms),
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
            "state": .08 * (record.kind in ("state", "concept")),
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
        if kind not in (None, "cluster", "concept", "state", "note", "passage", "source", "summary"):
            raise ValueError("Unknown record type")
        query = label(query, 500)
        until = day(as_of) if as_of else "9999-12-31"
        terms = _keywords(query)
        if len(terms) > 50:
            raise ValueError("Shorten query to 50 terms")
        if kind == "cluster" or (kind is None and query.startswith("cluster:")):
            return self._cluster_search(query, terms, limit, as_of)
        # Stable IDs resolve directly, including intentionally historical references.
        exact = self._store.get(query)
        if exact and exact.kind == "concept":
            exact = self._revision_at(query, until)
        if (exact and exact.kind != "context" and exact.private_topic in (None, self._topic)
                and (history or not exact.retired)
                and not (exact.kind == "note" and self._store.has_retired_evidence(exact.ref))
                and (not kind or kind == exact.kind) and (exact.date or "") <= until):
            result = [_search_page(self._flags(exact, until), terms)]
            capture(result)
            return result
        ranking = self._rank(query, terms, until, history, kind, semantic)
        result = [replace(hit, record=self._flags(hit.record, until))
                  for _, _, _, hit in ranking[:limit]]
        capture(result)
        if suggest and not (self._topic or history or as_of or kind):
            extra = self._suggest(query, {p.record.ref for p in result})
            if extra:
                result.append(extra)
        return result

    def _rank(self, query, terms, until, history, kind, semantic, *, fetch=False):
        scores = self._store.candidates(query, terms, self._topic, until, history, kind, semantic)
        ranking = []
        for ref, (lexical, similarity) in scores.items():
            record = self._get(ref)
            # Don't teach a link solely because a source was captured in the
            # month named alongside a subject. Pure date searches still work.
            if fetch and record.date and not similarity:
                matched = terms & _terms(metadata(record))
                if (matched and matched != terms
                        and not matched.intersection(_terms(metadata(replace(record, date=None))))
                        and not terms.intersection(_terms(record.content))):
                    continue
            hit = _search_page(record, terms)
            if fetch:
                # BM25 rank alone gives even an incidental first hit full credit.
                body = terms & _terms(hit.record.content)
                if record.kind == "concept" and not body:
                    continue
                date_match = record.date and terms <= (
                    _terms(metadata(record)) - _terms(metadata(replace(record, date=None))))
                if not date_match and similarity < .50 and len(body) < min(2, len(terms)):
                    continue
            parts = self._score_parts(query, terms, record, hit, lexical, similarity)
            ranking.append((sum(parts.values()), record.date or "", ref, hit))
        includes_concepts = kind in (None, "concept") or (isinstance(kind, tuple) and "concept" in kind)
        if (until != _LATEST or history) and includes_concepts:
            for record in self._store.concepts(self._topic, until=until, history=history,
                                               superseded_only=not history):
                if record.ref in scores or not terms.intersection(_terms(metadata(record) + " " + record.content)):
                    continue
                hit = _search_page(record, terms)
                parts = self._score_parts(query, terms, record, hit, 0., 0.)
                ranking.append((sum(parts.values()), record.date or "", record.ref, hit))
        ranking.sort(key=lambda hit: hit[2])
        ranking.sort(key=lambda hit: hit[:2], reverse=True)
        return ranking

    def fetch(self, query, limit=5, *, token_budget=2000, semantic=True, associations=True,
              intent=True, conversation_id=None, turn_id=None, prompt=None, fetch_id=None) -> FetchResult:
        """Fetch current L2/L3 context. Both host IDs opt public requests into logging."""
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("Expected a limit from 1 to 20")
        if type(token_budget) is not int or token_budget < 0:
            raise ValueError("Expected a nonnegative token budget")
        if (conversation_id is None) != (turn_id is None) or (fetch_id is not None and turn_id is None):
            raise ValueError("Capture requires both conversation_id and turn_id")
        turn = None
        if conversation_id is not None:
            turn = label(conversation_id, 256), label(turn_id, 256)
        original = query if prompt is None else prompt
        if not isinstance(original, str) or not original.strip():
            raise ValueError("Expected the original prompt")
        query = label(query, 500)
        terms = _keywords(query)
        if len(terms) > 50:
            raise ValueError("Shorten query to 50 terms")
        now = day(self._clock())
        event = dict(prompt=original, query=query, timestamp=_timestamp(now), token_budget=token_budget,
                     options=dict(semantic=semantic, associations=associations, intent=intent),
                     limit=limit, direct=[], states=[], associations=[], intent=[], delivered=[], expansions=[])
        exact = self._store.get(query)
        if exact and exact.kind == "concept":
            exact = self._revision_at(query, now)
        if exact and (exact.kind not in ("passage", "state", "summary", "concept")
                      or exact.private_topic not in (None, self._topic)
                      or exact.retired or not self._store.is_current(query, now)):
            exact = None
        # Independently rank each layer so a common L3 term cannot crowd L2
        # out of the candidate pool. Only direct L3 matches become observations.
        for kind in ("passage", ("state", "summary", "concept")):
            direct = kind == "passage"
            lane = event["direct" if direct else "states"]
            if exact:
                ranking = [(3., exact.date, query, page(exact))] if direct == (exact.kind == "passage") else []
            else:
                ranking = self._rank(query, terms, now, False, kind, semantic, fetch=True)
            for score, _, ref, hit in ranking:
                # A strong multi-term match makes partial matches less useful.
                if direct and lane and len(terms) >= 3 and score < (2 / 3) * lane[0]["score"]:
                    break
                record = hit.record
                reason = "direct" if direct else "state"
                if not direct:
                    evidence = record.evidence or ((record.source,) if record.source else ())
                    concept = record.kind == "concept"
                    if not evidence and not concept:
                        continue
                    flags = self._flags(record, now).flags
                    if set(flags) & {"stale", "disputed"} or any(not self._store.is_current(e, now) for e in evidence):
                        continue
                    if not concept and any(self._get(e).private_topic != record.private_topic for e in evidence):
                        continue
                    # Neutralize search's original/verbatim bias for grounded
                    # syntheses. A conflict never earns a synthesis preference.
                    if evidence and "conflict" not in flags and not exact:
                        score += .16 if record.kind == "state" else .24
                    if concept:
                        reason = "concept"
                candidate = dict(ref=ref, score=score, reason=reason)
                if record.revision is not None:
                    candidate["revision"] = record.revision
                lane.append(candidate)
                if len(lane) >= limit:
                    break
        if associations and not self._topic and event["direct"]:
            graph = Associations(self._store, now, self._policy, exclude_turn=turn)
            for seed in event["direct"][:3]:
                for rank, (ref, proofs) in enumerate(graph.related(seed["ref"])):
                    if self._get(ref).kind == "passage":
                        event["associations"].append(dict(
                            ref=ref, score=seed["score"] * .8 / (1 + .1 * rank),
                            reason="association via " + seed["ref"], via=seed["ref"], proofs=proofs))
        if intent and not self._topic and not exact:
            event["intent"] = self._intent(terms, original, now, turn)
        hits, tokens = self._pack(event, terms, now)
        key = None
        if turn and not self._topic:
            key = identifier("fetch") if fetch_id is None else label(fetch_id, 256)
            event.update(conversation_id=turn[0], turn_id=turn[1], tokens=tokens)
            self._store.remember_fetch(key, event)
        return FetchResult(tuple(hits), tokens, token_budget, key)

    def _intent(self, terms, original, now, turn):
        prompts = (terms, _keywords(original))
        matches = []
        for key, prior in self._store.retrievals(until=now, recent=True):
            if (prior["conversation_id"], prior["turn_id"]) == turn:
                continue
            words = _keywords(prior["prompt"])
            overlap = max(len(words & p) / max(1, len(words | p)) for p in prompts)
            score = overlap * self._policy.weight(prior["timestamp"][:10], now)
            if score >= .5:
                for rank, ref in enumerate(prior["direct"][:3]):
                    if self._store.is_current(ref, now):
                        matches.append(dict(ref=ref, score=score / (1 + .2 * rank), via=key,
                                            reason="intent via " + key))
        return sorted(matches, key=lambda m: m["score"], reverse=True)[:20]

    def _pack(self, event, terms, now):
        # Stable ties prefer current syntheses, then linked evidence, then
        # direct matches. Never sum votes from overlapping retrieval paths.
        candidates = event["states"] + event["associations"] + event["direct"] + event["intent"]
        seen, texts, represented, concept_citations = set(), set(), set(), set()
        selected = []
        ranked = sorted(candidates, key=lambda m: m["score"], reverse=True)
        direct = {hit["ref"] for hit in event["direct"]}
        # Three long exchanges can exhaust the default budget. Keep one strong
        # new neighbor in that window when direct matches would fill it.
        if len(direct) >= 3 and all(c["reason"] == "direct" for c in ranked[:3]):
            threshold = .6 * event["direct"][0]["score"]
            for i, candidate in enumerate(ranked[3:], 3):
                if candidate["score"] < threshold or candidate["reason"] in ("state", "concept"):
                    break
                if candidate["ref"] not in direct and "proofs" in candidate:
                    ranked.insert(2, ranked.pop(i))
                    break
        for candidate in ranked:
            if candidate["ref"] in seen:
                continue
            if (revision := candidate.get("revision")) is not None:
                record = self._get_revision(candidate["ref"], revision)
            else:
                record = self._get(candidate["ref"])
            if (record.source in concept_citations
                    or (record.kind == "concept" and represented.intersection(record.evidence))):
                continue
            text = record.content.strip().casefold()
            if text in texts:
                continue
            selected.append((candidate, record))
            texts.add(text)
            seen.add(record.ref)
            represented.add(record.ref)
            if record.source:
                represented.add(record.source)
            if candidate["reason"] in ("state", "concept"):
                seen.update(record.evidence)
            if record.kind == "concept":
                concept_citations.update(record.evidence)
            if len(selected) == event["limit"]:
                break

        hits, total = [], 0
        for i, (candidate, record) in enumerate(selected):
            # Reserve room for up to three results. Redistribute unused space.
            remaining = event["token_budget"] - total
            if not remaining:
                break
            allowance = max(1, remaining // max(1, min(3, len(selected)) - i))
            hit = _fetch_page(self._flags(record, now), terms, allowance, self._count)
            if not hit:
                continue
            if hits and event["token_budget"] >= 200 and hit.next_offset and len(hit.record.content) < 200:
                continue
            hit = replace(hit, opening="", reason=candidate["reason"])
            tokens = self._count(hit.record.content)
            total += tokens
            hits.append(hit)
            event["delivered"].append(dict(candidate, kind=record.kind, source=record.source,
                                           evidence=record.evidence, tokens=tokens, offset=hit.offset,
                                           next_offset=hit.next_offset, length=len(hit.record.content)))
        return hits, total
