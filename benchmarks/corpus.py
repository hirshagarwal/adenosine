"""Seeded multi-speaker transcripts and a small, editable JSON Lines format."""
from datetime import date, timedelta
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import random


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = Path(__file__).resolve().parent / "fixtures" / "examples.jsonl"
GENERATED = ROOT / "local" / "corpora" / "generated"

# Each decision has a literal cue, a paraphrase and a distinct follow-up topic.
DECISIONS = [
    ("The automobile is parked inside the garage.", "automobile parked", "Where did we leave the car?", "parking"),
    ("The plumber will replace the leaking pipe.", "leaking pipe", "Who can fix the water damage?", "repair"),
    ("We will reimburse the train fare.", "reimburse train", "Can I get my rail ticket refunded?", "refund"),
    ("The caterer is preparing a dairy-free menu.", "caterer menu", "Can we eat without milk or cheese?", "lunch"),
    ("We need a sign language interpreter on stage.", "interpreter stage", "Who will help deaf guests follow the talk?", "access"),
    ("The batteries go to the recycling depot.", "batteries depot", "Where do we dispose of power cells?", "pickup"),
    ("We postponed the concert because of thunder.", "concert thunder", "Why was the show delayed?", "rescheduling"),
    ("An electrician will inspect the wiring.", "inspect wiring", "Who will check the power cables?", "inspection"),
    ("The lending desk has spare umbrellas.", "spare umbrellas", "What can visitors borrow if it rains?", "loan"),
    ("We cancelled the hotel reservation.", "hotel reservation", "Do we still have a room booked?", "cancellation"),
    ("The photographer will deliver prints by courier.", "photographer prints", "How will the pictures arrive?", "delivery"),
    ("The return flight departs from Madrid.", "flight Madrid", "Where does the plane home take off?", "itinerary"),
]
NAMES = "Ada Kai Mira Noor Ren Max Júlia André Zoe Dana Sam Eli Lin Ben Amal Oscar".split()
COLORS = "Amber Silver Green Blue Gold Coral Red White Violet Indigo Black Jade Azure Copper Rose Navy".split()
PLACES = "Cove Basin Orchard Hill Ridge River Dune Mill Point Lake Dock Valley Bay Park Creek Grove".split()
DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
NOTES = [
    "The minutes from last week are in the shared folder.",
    "Did anyone hear back from the venue?",
    "We can use the smaller room if attendance drops.",
    "Please send a summary to the volunteers.",
    "Did we settle the transport question?",
    "I have to step away for a minute. Please keep going.",
    "There was a typo on the printed schedule.",
    "The budget review is still pending.",
    "I will call the front desk after lunch.",
    "Can we move the planning call to the morning?",
    "We had a similar request on the last project.",
    "Let's leave a few minutes for questions.",
]


def generate(size, seed):
    """Yield complete labeled conversations. Earlier rows stay fixed as size grows."""
    rng = random.Random(seed)
    assignments = list(product(COLORS, PLACES, DECISIONS))
    categories = ("keyword", "paraphrase", "speaker", "multi", "distractor",
                  "keyword", "private", "long", "paraphrase", "date")
    for i in range(size):
        category = categories[i % len(categories)]
        # Repeat projects and decisions, never the same pair. Otherwise another
        # transcript could contain an equally good answer to a labeled question.
        cycle, position = divmod(i, len(assignments))
        if position == 0:
            rng.shuffle(assignments)
        color, place, (decision, cue, paraphrase, subject) = assignments[position]
        project = f"{color} {place}" + (f" phase {cycle+1}" if cycle else "")
        speaker, lead, guest = rng.sample(NAMES, 3)
        weekday = rng.choice(DAYS)
        when = date(2024, 1, 1) + timedelta(days=rng.randrange(730))
        ticket = f"WK{50000+i}"
        followup = f"{lead} will send the {subject} confirmation on {weekday}."
        turns = [(rng.choice([speaker, lead, guest]), note)
                 for note in rng.sample(NOTES, rng.randint(5, 10))]
        # Give the same names, topics and dates to competing evidence.
        turns.insert(1, (guest, f"Can we settle the open item for {project}?"))
        turns.insert(rng.randint(2, len(turns)), (speaker, f"{ticket} for {project}. {decision}"))
        turns.append((lead, f"Next steps for {project}. {followup}"))
        if category == "long":
            turns.insert(2, (guest, "Here are the notes from each table.\n" + "\n".join(
                f"Table {n+1} — {rng.choice(NOTES)}" for n in range(115))))
        sep = "\r\n" if i % 3 == 0 else "\n"
        content = sep.join(f"[10:{j:02d}] {name}: {line}" for j, (name, line) in enumerate(turns))
        row = dict(id=f"call-{i+1:05d}", title=f"{project} planning", date=when.isoformat(),
                   content=content, questions=[])
        if category == "private":
            row["private_topic"] = f"group-{rng.randrange(4)}"
        if category != "distractor":
            queries = {
                "keyword": f"{project} {cue}",
                "paraphrase": f"{project} {paraphrase}",
                "speaker": f"{speaker} {project} {cue}",
                "multi": f"{project} {cue} confirmation {lead} {weekday}",
                "date": f"{project} {when.isoformat()} {cue}",
                "private": ticket,
                "long": f"{ticket} {cue}",
            }
            answers = [decision, followup] if category == "multi" else [decision]
            row["questions"].append(dict(category=category, query=queries[category], answers=answers))
        yield row


def generated_corpus(size, seed, root=None):
    """Keep immutable, content-addressed inputs for comparing later runs."""
    examples_path = (root / EXAMPLES.name) if root is not None else EXAMPLES
    if size == 0:
        return examples_path
    examples = examples_path.read_bytes().rstrip() + b"\n"
    rows = (json.dumps(row, ensure_ascii=False) + "\n" for row in generate(size, seed))
    data = examples + "".join(rows).encode("utf-8")
    out_dir = (root / "generated") if root is not None else GENERATED
    path = out_dir / f"calls-{size}-{seed}-{sha256(data).hexdigest()[:12]}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(data)
    elif path.read_bytes() != data:
        raise ValueError(f"Generated file has local edits. Move it before regenerating {path}")
    return path


def load(path):
    data = path.read_bytes()
    rows = []
    seen = set()
    for line, text in enumerate(data.decode("utf-8-sig").splitlines(), 1):
        try:
            row = json.loads(text)
            key = row["id"]
            if not isinstance(key, str) or not key.strip() or key in seen:
                raise ValueError("Expected a unique string id")
            if "replaces" in row and row["replaces"] not in seen:
                raise ValueError("replaces must identify an earlier line")
            if not isinstance(row.get("questions", []), list):
                raise ValueError("Expected a list of questions")
            for question in row.get("questions", []):
                answers = question["answers"]
                if not isinstance(answers, list) or not answers or not all(
                        isinstance(a, str) and a.strip() for a in answers):
                    raise ValueError("Expected one or more answer snippets")
                if not isinstance(question["query"], str) or not question["query"].strip():
                    raise ValueError("Expected a query")
                if type(question.get("history", False)) is not bool:
                    raise ValueError("history must be a boolean")
            seen.add(key)
            rows.append(row)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Corpus line {line}: {exc}") from exc
    if not any(row.get("questions") for row in rows):
        raise ValueError("The corpus has no questions")
    return rows, sha256(data).hexdigest()
