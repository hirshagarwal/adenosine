"""Run with uv run examples/consolidate.py and paste the model's JSON on one line."""
from adenosine import InMemoryStore, Memory
from adenosine.consolidation import consolidate


with InMemoryStore() as store:
    store.ingest("Mia: I'm interviewing at two venture capital firms.",
                 title="Career update", date="2026-02-01", media="chat",
                 author="Mia", fidelity="verbatim")

    # Replace input with your LLM function to automate this step.
    print("Give the following prompt to your LLM, then paste its one-line reply here.\n")
    state_ids = consolidate(store, input)
    memory = Memory(store)
    for ref in state_ids:
        state = memory.read(ref).record
        print("L3 evidence:", memory.read(state.evidence[0]).record.content)
        print("L2 fact:", state.content)
    print("L1 directory:", memory.read().directory)
