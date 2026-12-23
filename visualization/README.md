# Adenosine recall explorer

Open [index.html](index.html) directly in a modern browser. Keep the files in this folder together. The demo works offline and does not read or write the test corpus, benchmark reports or memory store.

Choose a question or press **Run recall**. Use the timeline to pause at a stage. Hover over an upper **L1** column to highlight its links or select it to read the corresponding directory entries. Select a topic in the directory or the lower field to zoom in, then open **L2** for the topic state, **L3** for the quoted passage or **L4** for the original message or transcript. **Esc** closes the current dialog or fits the whole field.

## What the demo represents

The three L1 columns represent tasks in the same shared focus. Each points down to three of the 37 L2 topics. These nine directory entries stay fixed when the query changes. Each upper column lights up with its strongest linked topic. The counts at the bottom cover L2 topics only.

During playback the columns stay in place. Light travels along the directory links and the arcs between L2 topics. The grouping, arcs, activation percentages, candidate lists and timings are simulated.

- [demo.js](demo.js) contains the example records and three ranked result sets.
- [app.js](app.js) controls playback, selection and record inspection. The `signal` function supplies the illustrative activation curves.
- [field.js](field.js) draws the columns and handles navigation.
- [styles.css](styles.css) and [index.html](index.html) define the interface.
- [assets/](assets/) contains the dark-background mark and Outfit wordmark font from the supplied Adenosine logo package, with the [font license](assets/Outfit-OFL.txt).

For future integration, see [evaluation](../docs/evaluation.md) and [memory layers](../docs/architecture.md). Benchmark reports omit query and transcript text. A replay with readable evidence would also need the matching corpus or an explicit export of the relevant records.
