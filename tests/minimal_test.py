from adenosine import InMemoryStore, Memory

with InMemoryStore() as store:
    # This example allows writing L2 state without a source citation.
    memory = Memory(store, approved_note="state")
    message_1 = "Preparing for investor meeting"
    message_2 = "Searching for new job"
    memory.write("L1", message_1)
    state_id = memory.write(
        "state", message_2, topic="Career", item="Me", fact="Goal"
    )

    retrieved_L1 = memory.read("L1").record.content
    retrieved_L2 = memory.read(state_id).record.content
    print("L1:", retrieved_L1)
    print("L2:", retrieved_L2)

    assert retrieved_L1 == message_1
    assert retrieved_L2 == message_2
