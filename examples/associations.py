"""Follow two L3 passages into L2 and watch their connection fade."""
from adenosine import InMemoryStore, Memory

now = "2026-01-01"
with InMemoryStore() as store:
    memory = Memory(store, clock=lambda: now)
    source = store.ingest("Mia: The interview is Friday.\nLeo: Take the noon train.",
                          title="Interview travel", date=now, media="chat",
                          author="demo", fidelity="verbatim")
    passages = store.evidence(source)
    print("L2 after import:", memory.read("L2").record.content or "(empty)")

    for question in ("Can I reach the interview?", "Which train fits the interview?"):
        # Both passages helped with this completed request.
        memory.write("use", question, looked_up=passages, helpful=passages)
        print("L2 after feedback:", memory.read("L2").record.content or "(empty)")

    group, = memory.clusters()
    print("L1 directory:", memory.read().directory[0])
    print("Inside the cluster:")
    print(memory.read(group.ref).record.content)

    now = "2026-04-01"  # After 90 days, support drops from 2 to 1.
    print("L2 after 90 days:", memory.read("L2").record.content or "(empty)")
    print("L3 still available:", memory.read(passages[0]).record.content.strip())
