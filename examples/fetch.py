"""Compare direct and associative recall for a synthetic job search, entirely in memory."""
from adenosine import InMemoryStore, Memory


def main():
    with InMemoryStore() as store:
        memory = Memory(store, clock=lambda: "2026-01-15")
        for text in (
            "Anima wants to reconnect in January about the Founding Clinical Engineer role.",
            "My minimum base salary is $200k.",
            "I want authority to block a clinical release.",
            "The next step on Strata is enclosure CAD.",
        ):
            store.ingest(text, title="Notes", date="2026-01-01", media="document",
                         author="example", fidelity="verbatim")

        for turn, query in enumerate(("Anima", "salary", "authority"), start=1):
            memory.fetch(query, conversation_id="evaluation", turn_id=str(turn), limit=1)

        # Keep intent matching off to isolate the effect of one-hop links.
        query = "Anima"
        for enabled in (False, True):
            result = memory.fetch(query, associations=enabled, intent=False)
            print("With associations" if enabled else "Direct only")
            for hit in result.hits:
                print(f"  {hit.reason} · {hit.record.content}")


if __name__ == "__main__":
    main()
