"use strict";

const $ = id => document.getElementById(id);
const S = { snap: null, log: [], selected: null, search: null, opened: new Set(), helpful: new Set(),
  conversation: crypto.randomUUID(), pending: null, searching: false };
const DEMO_QUERIES = [
  "What time does the morning ferry leave Pier 9 and are bikes welcome?",
  "Do I need a bike reservation and when does boarding close?",
];

function quantity(n, unit) {
  return n.toLocaleString() + " " + unit + (n === 1 ? "" : "s");
}

const PARTS = [
  ["coverage", "Term coverage"], ["lexical", "Keyword rank"], ["semantic", "Embedding similarity"],
  ["phrase", "Exact phrase"], ["original", "Original"], ["verbatim", "Quotable"], ["state", "Dated fact"],
];

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
function name(ref) {
  return S.snap.labels[ref] || ref.replace(/:([0-9a-f]{6})[0-9a-f]{18,}/, ":$1…");
}
function chip(ref, label = name(ref), fetchId) {
  return `<button type="button" class="ref" data-ref="${esc(ref)}"${fetchAttr(fetchId)} title="${esc(ref)}">${esc(label)}</button>`;
}
function fetchAttr(fetchId) {
  return fetchId ? ` data-fetch-id="${esc(fetchId)}"` : "";
}
function withRefs(value) {
  return value.split(/(\[(?:cluster|state|use|topic|ev|src):[^\]\n]+\])/g)
    .map((s, i) => {
      if (i % 2 === 0) return esc(s);
      const ref = s.slice(1, -1);
      return chip(ref, ref.startsWith("topic:") ? ref.slice(6) : ref.split(":")[0]);
    }).join("");
}
function lines(value) {
  return value.split(/[,\n]/).map(s => s.trim()).filter(Boolean);
}
function bar(value, max, threshold) {
  const tick = threshold ? `<i style="left:${100 * threshold / max}%"></i>` : "";
  return `<span class="bar"><b style="width:${Math.min(100, 100 * value / max)}%"></b>${tick}</span>`;
}
function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => $("toast").hidden = true, 4500);
}
function tab(group, key) {
  const nav = document.querySelector(`nav[data-group="${group}"]`);
  for (const b of nav.children) b.classList.toggle("on", b.dataset.tab === key);
  for (const pane of nav.parentElement.querySelectorAll(":scope > .pane")) pane.classList.toggle("on", pane.dataset.pane === key);
}

async function request(url, body) {
  const response = await fetch(url, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body } : {});
  const data = await response.json();
  if (!response.ok) throw Error(data.error || "Request failed");
  return data;
}
async function run(op, params = {}, file = null) {
  try {
    const message = await (file ? request("/api/conversations", file) : request("/api/op", JSON.stringify({ op, params })));
    receive(message);
    const e = message.entry;
    if (!e.ok) { toast(e.error); return null; }
    return e;
  } catch (err) {
    toast(err.message);
    return null;
  }
}
function clearQuery() {
  S.search = null;
  S.opened.clear();
  S.helpful.clear();
  $("hits").replaceChildren();
  $("feedback").hidden = true;
}
function newConversation() {
  S.conversation = crypto.randomUUID();
  S.pending = null;
  clearQuery();
  $("conversation-status").textContent = "New conversation started.";
}
function resetForms() {
  newConversation();
  $("reader").close();
  document.querySelectorAll("form").forEach(f => {
    f.reset();
    delete f.dataset.dirty;
  });
  updateQueryMode();
  $("toast").hidden = true;
  $("page").replaceChildren();
  for (const id of ["s-uses", "s-graph", "changes", "ranking", "calls", "result", "op-head"]) $(id).replaceChildren();
  tab("store", "layers");
  tab("action", "search");
}
function receive({entry, snapshot}) {
  // The POST response and live stream carry the same operation.
  if (entry.id <= (S.log.at(-1)?.id || 0)) return;
  if (entry.op === "reset" && entry.ok) {
    S.log = [];
    resetForms();
  }
  S.log.push(entry);
  S.log = S.log.slice(-60);
  S.selected = entry;
  S.snap = snapshot;
  render(["reset", "conversations", "ingest"].includes(entry.op));
}
async function refresh() {
  const previous = S.log.at(-1);
  const data = await request("/api/state");
  if (!data.snapshot.fetchSupported) {
    $("live").textContent = "Restart the Python server to load this version";
    $("live").classList.remove("up");
    return;
  }
  const last = S.log.at(-1);
  if (last !== previous && (data.log.at(-1)?.id || 0) < last?.id) return;
  if (S.snap && data.snapshot.archiveId !== S.snap.archiveId) resetForms();
  else if (last && (data.log.at(-1)?.id || 0) < last.id) return;
  S.snap = data.snapshot;
  S.log = data.log;
  S.selected = S.log.at(-1);
  render(true);
}
function connect() {
  const events = new EventSource("/api/events");
  events.onopen = () => {
    $("live").textContent = "Live";
    $("live").classList.add("up");
    refresh().catch(err => toast(err.message));
  };
  events.onerror = () => {
    $("live").textContent = "Reconnecting";
    $("live").classList.remove("up");
  };
  events.onmessage = ev => receive(JSON.parse(ev.data));
}

function opTitle(e) {
  const p = e.params;
  const detail = p.query || p.ref || p.exchange_id || p.question || p.title || p.content || (p.days ? "+" + p.days + " days" : p.date) || p.mode || "";
  return e.op + (detail ? " · " + String(detail).slice(0, 48) : "");
}

function renderOp() {
  const e = S.selected;
  $("op-head").textContent = e ? `#${e.id} ${opTitle(e)} · ${e.ms.toFixed(1)} ms · ${e.ok ? "OK" : e.error}` : "Run a query to inspect its ranking and calls.";
  if (!e) {
    for (const id of ["changes", "calls", "ranking", "result"]) $(id).replaceChildren();
    return;
  }
  renderCalls(e);
  renderRanking(e);
  $("changes").innerHTML = e.changes.map(c => `<div class="change">${esc(c.text)}<div>${c.refs.slice(0, 6).map(r => chip(r)).join("")}</div></div>`).join("") ||
    `<p class="hint">${e.ok ? "No change to memory." : esc(e.error)}</p>`;
  $("result").textContent = e.ok ? JSON.stringify(e.result, null, 2) : e.error;
}

function renderCalls(e) {
  if (["reset", "conversations"].includes(e.op)) {
    $("calls").textContent = "Bulk operation. See JSON for the report.";
    return;
  }
  const total = e.trace.ms || 1;
  const rows = [];
  const walk = (span, depth) => {
    rows.push(`<div class="call layer-${span.layer}" style="--d:${depth}">
      <div class="call-line">
        <span class="name">${esc(span.name)}</span>
        ${span.calls > 1 ? `<span class="times">×${span.calls}</span>` : ""}
        ${span.error ? `<span class="err">${esc(span.error)}</span>` : ""}
        <span class="grow"></span>
        <span class="sql" title="SQL statements, including nested calls">${span.sqlCount ? span.sqlCount + " sql" : ""}</span>
        <span class="ms">${span.ms.toFixed(2)} ms</span>${bar(span.ms, total)}
      </div>
      <div class="call-detail">${(span.samples || []).map((s) =>
        `<div class="sample"><code>(${esc((s.args || []).map((a) => typeof a === "string" ? a : JSON.stringify(a)).join(", "))})</code> → <code>${esc(JSON.stringify(s.result))}</code></div>`).join("")}
        ${span.sql.length ? `<details><summary>${span.sql.length} statements in this call</summary>${span.sql.map((q) => `<pre>${esc(q)}</pre>`).join("")}</details>` : ""}
      </div></div>`);
    span.children.forEach((c) => walk(c, depth + 1));
  };
  walk(e.trace, 0);
  $("calls").innerHTML = `<p class="hint">Repeated calls are merged (×N, total time). Click a row for arguments, results and SQL.</p>` + rows.join("");
}

function renderRanking(e) {
  const el = $("ranking");
  if (!["fetch", "search"].includes(e.op) || !e.ok) {
    el.innerHTML = `<p class="hint">Ranking appears after a successful query.</p>`;
    return;
  }
  const fetched = e.op === "fetch";
  const delivery = fetched ? `<h3>Delivered context</h3>
    <p class="hint">${e.result.tokens} / ${e.result.token_budget} tokens</p>
    ${e.result.hits.length ? `<ol>${e.result.hits.map(hit =>
      `<li>${chip(hit.record.ref, titleOf(hit.record))} ${hitReason(hit)}</li>`).join("")}</ol>`
      : '<p class="hint">No context returned.</p>'}` : "";
  if (!e.scores.length) {
    el.innerHTML = delivery + `<p class="hint">No keyword or vector candidates were scored.</p>`;
    return;
  }
  const max = Math.max(...e.scores.map((r) => r.total), 1);
  const legend = PARTS.map(([k, d], i) => `<span title="${esc(d)}"><i class="p${i}"></i>${k}</span>`).join("");
  el.innerHTML = delivery + `<p class="hint">Keyword and vector candidates are scored by
    <code>coverage + .30·lexical + .90·semantic + .40·phrase + .12·original + .12·verbatim + .08·state</code>.
    ${fetched ? "Fetch also considers grounded facts, associations and intent matches before packing context into the budget."
      : "Candidates are ordered by score, then newer dates, then record ID."}</p>
    <div class="parts-legend">${legend}</div>
    <table class="rank"><thead><tr><th>#</th><th>candidate</th><th>score</th><th>breakdown</th><th>raw lex / sim</th></tr></thead><tbody>
    ${e.scores.map((r, i) => `<tr class="${r.returned ? "returned" : ""}">
      <td>${i + 1}</td><td>${chip(r.ref, r.title || name(r.ref))}</td><td><b>${r.total.toFixed(3)}</b></td>
      <td><span class="stack">${PARTS.map(([k], j) => r.parts[k] > 0 ? `<i class="p${j}" style="width:${(100 * r.parts[k]) / max}%" title="${k} ${r.parts[k].toFixed(3)}"></i>` : "").join("")}</span></td>
      <td class="muted">${r.lexical.toFixed(2)} / ${r.similarity.toFixed(2)}</td></tr>`).join("")}
    </tbody></table>`;
}

function titleOf(r) {
  return r.kind === "passage" ? r.title + " #" + r.ref.split(":").at(-1) : r.title || name(r.ref);
}
function evidenceButtons(ref) {
  return `<button type="button" data-cite="${esc(ref)}">Cite in fact</button>
    <button type="button" data-focus="${esc(ref)}">Link to focus</button>`;
}
function flags(r) {
  return (r.flags || []).map(f => `<span class="flag">${esc(f)}</span>`).join(" ");
}
function helpfulBox(ref) {
  return `<label class="helpful"><input type="checkbox" data-helpful="${esc(ref)}" ${S.helpful.has(ref) ? "checked" : ""}> Helpful</label>`;
}
function hitReason({reason}) {
  if (reason === "direct") return "Direct match";
  if (reason === "state") return "Grounded L2 match";
  const association = "association via ";
  if (reason.startsWith(association)) return "Association via " + chip(reason.slice(association.length));
  if (reason.startsWith("intent via ")) return "Intent match";
  return withRefs(reason);
}
function queryHits(entry) {
  if (entry.op === "fetch") return entry.result.hits;
  const {direct, suggestion} = entry.result;
  return suggestion ? [...direct, suggestion] : direct;
}
function renderHits() {
  const e = S.search;
  if (!e) {
    const demo = S.snap.mode === "demo";
    $("hits").innerHTML = demo ? `<div class="guide"><h2>Try the two sample chats</h2>
      <p>Fetch both queries in this conversation with automatic learning enabled to see a link and group in L2. Mark helpful exchanges to record feedback.</p>
      ${DEMO_QUERIES.map(q => `<button data-query="${esc(q)}">${esc(q)} →</button>`).join("")}</div>`
      : S.snap.counts.passage ? '<p class="hint">Search for a name, a decision or a phrase from your archive.</p>'
        : '<div class="guide"><h2>Start with a conversation</h2><button data-action="import">Import chats →</button></div>';
    return;
  }
  const fetched = e.op === "fetch";
  const hits = queryHits(e);
  const fetchLink = fetchAttr(e.result.fetch_id);
  const card = hit => {
    const r = hit.record;
    const score = fetched ? null : e.scores.find(row => row.ref === r.ref);
    const stable = ["source", "passage", "state", "summary"].includes(r.kind);
    return `<article class="card">
      <div class="row">${chip(r.ref, titleOf(r), e.result.fetch_id)}<span class="hint">${esc(r.date)} · ${esc(r.turns ? "exchange" : r.kind)}</span>${flags(r)}
        ${score ? `<b class="score">${score.total.toFixed(2)}</b>` : ""}</div>
      ${hit.reason ? `<p class="reason">${hitReason(hit)}</p>` : ""}
      ${hit.opening ? `<p class="exchange-text">${esc(hit.opening)}\n…</p>` : ""}
      <p${r.turns ? ' class="exchange-text"' : ""}>${esc(r.content)}</p><div class="row">
        ${(fetched || r.turns) && hit.offset ? `<button data-ref="${esc(r.ref)}" data-offset="${hit.offset}"${fetchLink}>Read matching section</button>` : ""}
        ${fetched && hit.next_offset != null ? `<button data-ref="${esc(r.ref)}" data-offset="${hit.next_offset}"${fetchLink}>Continue reading →</button>` : ""}
        ${stable ? helpfulBox(r.ref) : ""}
        ${["passage", "source"].includes(r.kind) ? evidenceButtons(r.ref) : ""}
        ${r.kind === "cluster" ? '<span class="hint">Open this group to select individual passages.</span>' : ""}
      </div></article>`;
  };
  const nextDemo = S.snap.mode === "demo" && e.params.query === DEMO_QUERIES[0]
    ? `<button data-query="${esc(DEMO_QUERIES[1])}">${esc(DEMO_QUERIES[1])} →</button>` : "";
  const count = fetched ? hits.length : e.result.direct.length;
  $("hits").innerHTML = `<div class="row hits-head"><b>${quantity(count, "result")}</b>
    ${fetched ? `<span class="hint">${e.result.tokens} / ${e.result.token_budget} tokens</span>` : ""}
    <button data-inspect="${e.id}">View ranking</button>
    ${e.changes.length ? `<button data-inspect="${e.id}" data-view="changes">View changes</button>` : ""}</div>
    <p class="hint">“${esc(e.params.query)}”</p>${nextDemo}` + hits.map(card).join("");
  updateFeedback();
}
function updateFeedback() {
  $("feedback").hidden = !S.search;
  if (!S.search) return;
  const done = S.search.recorded;
  document.querySelectorAll("#hits [data-helpful]").forEach(input => {
    input.checked = S.helpful.has(input.dataset.helpful);
    input.disabled = done;
  });
  const shown = new Set([...$("hits").querySelectorAll("[data-helpful]")].map(x => x.dataset.helpful));
  const extra = [...S.opened].filter(ref => !shown.has(ref));
  $("extra").innerHTML = done ? "" : extra.map(r => `<div>${chip(r)} ${helpfulBox(r)}</div>`).join("");
  $("selection").textContent = `${S.helpful.size} helpful · ${S.opened.size} opened`;
  $("record-use").disabled = done || S.helpful.size > 12 || !S.opened.size || S.opened.size > 40;
  $("record-use").textContent = done ? "Use recorded" : "Record use";
  $("feedback-note").textContent = done ? "Run another query to record a new request."
    : "Opening a record or marking it helpful adds it to this request. Only checked results earn credit. Up to 12 helpful and 40 opened.";
}
function updateQueryMode() {
  const f = $("f-search");
  const fetched = f.kind.value === "fetch";
  $("fetch-options").hidden = $("fetch-options").disabled = !fetched;
  $("search-options").hidden = $("search-options").disabled = fetched;
  $("learning-controls").hidden = $("learning-note").hidden = $("conversation-status").hidden = !fetched;
  f.querySelector(".primary").textContent = fetched ? "Fetch" : "Search";
}
async function queryArchive() {
  const f = $("f-search");
  if (!S.snap || S.searching) return;
  const conversation = S.conversation;
  const fetched = f.kind.value === "fetch";
  const params = { query: f.query.value.trim(), limit: Number(f.limit.value),
    semantic: f.semantic.checked, archive_id: S.snap.archiveId };
  if (fetched) {
    Object.assign(params, {token_budget: Number(f.token_budget.value), associations: f.associations.checked,
      intent: f.intent.checked, prompt: f.prompt.value.trim() ? f.prompt.value : null});
  } else {
    Object.assign(params, {kind: f.kind.value || null, as_of: f.as_of.value || null,
      history: f.history.checked, suggest: f.suggest.checked});
  }
  if (fetched && f.learn.checked) {
    params.conversation_id = conversation;
    const key = JSON.stringify(params);
    if (S.pending?.key !== key) S.pending = {key, turn: crypto.randomUUID(), fetch: crypto.randomUUID()};
    params.turn_id = S.pending.turn;
    params.fetch_id = S.pending.fetch;
  }
  S.searching = true;
  const button = f.querySelector(".primary");
  button.disabled = true;
  const e = await run(fetched ? "fetch" : "search", params);
  S.searching = false;
  button.disabled = false;
  if (!e || conversation !== S.conversation) return;
  S.pending = null;
  clearQuery();
  S.search = e;
  renderHits();
  if ($("s-graph").classList.contains("on")) renderGraph();
  f.parentElement.scrollTop = 0;
}
async function read(params, fetchId) {
  const archive = S.snap.archiveId;
  const e = await run("read", params);
  if (!e || S.snap.archiveId !== archive) return;
  const {record: r, next_offset, directory} = e.result;
  const stable = ["passage", "source", "state", "summary"].includes(r.kind);
  const pick = stable && S.search && !S.search.recorded;
  if (pick) S.opened.add(r.ref);
  updateFeedback();
  $("page").innerHTML = `<h2>${esc(titleOf(r))}</h2><code>${esc(r.ref)}</code>
    <p class="hint">${[r.turns ? "exchange" : r.kind, r.date, r.speaker, r.fidelity, r.origin].filter(Boolean).map(esc).join(" · ")} ${flags(r)}</p>
    <pre>${["topic","directory","cluster"].includes(r.kind) ? withRefs(r.content) : esc(r.content)}</pre>
    ${directory.map(line => `<p>${withRefs(line)}</p>`).join("")}
    ${(r.evidence || []).map(ref => chip(ref)).join("")}
    <div class="row">
      ${r.previous ? chip(r.previous, r.turns ? "← Previous exchange" : "← Previous") : ""}
      ${r.source ? `<button data-ref="${esc(r.source)}" data-offset="${r.start}">Source · ${r.start}–${r.end}</button>` : ""}
      ${r.following ? chip(r.following, r.turns ? "Next exchange →" : "Next →") : ""}
      ${r.turns && (r.previous || r.following) ? `<button data-expand="${esc(r.ref)}"${fetchAttr(fetchId)}>View surrounding exchanges</button>` : ""}
      ${next_offset != null ? `<button id="more">Next page →</button>` : ""}
      ${stable ? chip("links:" + r.ref,"Links") : ""}
    </div>
    <div class="row">${pick ? helpfulBox(r.ref) : ""}
    ${["passage", "source"].includes(r.kind) ? evidenceButtons(r.ref) : ""}</div>
    <section id="exchange-context"></section>`;
  if ($("more")) $("more").onclick = () => read({...params, offset: next_offset}, fetchId);
  $("reader").showModal();
  $("reader").scrollTop = 0;
}

async function expand(button) {
  button.disabled = true;
  const anchor = button.dataset.expand;
  const entry = await run("expand", {exchange_id: anchor, fetch_id: button.dataset.fetchId,
    archive_id: S.snap.archiveId});
  if (!button.isConnected) return;
  button.disabled = false;
  if (!entry) return;
  const context = $("exchange-context");
  context.innerHTML = `<h2>Surrounding exchanges</h2>` + entry.result.map(({record, next_offset}) =>
    `<article class="card"><div class="row">${chip(record.ref, titleOf(record))}
      ${record.ref === anchor ? '<span class="hint">Current exchange</span>' : ""}</div>
      <pre>${esc(record.content)}</pre>
      ${next_offset != null ? `<button data-ref="${esc(record.ref)}" data-offset="${next_offset}">Continue reading →</button>` : ""}
    </article>`).join("");
  context.scrollIntoView({block: "start"});
}

function renderLayers() {
  const s = S.snap, c = s.counts;
  const min = s.policy.min_support;
  const p = c.passage || 0, n = c.source || 0;
  $("s-l3").innerHTML = `<div class="metric"><strong>${p.toLocaleString()}</strong> passage${p === 1 ? "" : "s"} <span>from ${quantity(n, "L4 source")}</span></div>
    <p class="hint">${s.imported ? `Latest import · ${s.imported.imported} added of ${quantity(s.imported.total, "chat")}` : "Each passage links back to its original source."}</p>`;
  const clusters = s.clusters.map(c => `<div class="cluster">${chip(c.ref)} <b>${c.strength.toFixed(2)} support</b>
    ${c.retrievals.length ? `<span class="hint">${quantity(c.retrievals.length, "retrieval turn")}</span>` : ""}
    <div>${c.members.map(r => chip(r)).join("")}</div></div>`).join("");
  const renderEdge = e => `<div class="edge">
    <div>${chip(e.a)} ↔ ${chip(e.b)}</div>
    ${e.uses.length ? `<div class="row">${bar(e.support, Math.max(min * 1.5,e.support), min)}
    <b>${e.support.toFixed(2)} / ${min}</b>
    <span class="${e.promoted ? "ok" : "hint"}">Feedback · ${e.promoted ? "In group" : e.strong ? "Outside groups" : "Forming"}</span></div>` : ""}
    ${e.automatic ? `<div class="hint">Automatic · ${e.automatic.support.toFixed(3)} / ${s.policy.retrieval_min_support} · ${quantity(e.automatic.turns.length, "retrieval turn")} · ${e.automatic.grouped ? "In group" : e.automatic.strong ? "Outside groups" : "Forming"}</div>` : ""}
    </div>`;
  const edges = s.edges.filter(e => e.uses.length || e.automatic?.strong).map(renderEdge).join("");
  const weak = s.edges.filter(e => !e.uses.length && !e.automatic?.strong);
  const facts = s.states.map(x => `<div class="fact ${x.flags.includes("historical") ? "old" : ""}">
    ${chip("topic:" + x.topic,x.topic)} ${esc(x.item)} · ${esc(x.fact)} · ${esc(x.date)} ${flags(x)}
    <div>${chip(x.ref)} ← ${x.evidence.map(r => chip(r)).join("")}</div></div>`).join("");
  $("s-l2").innerHTML = `<div class="metric"><strong>${s.clusters.length}</strong> group${s.clusters.length === 1 ? "" : "s"} <span>${quantity(c.state || 0, "dated fact")} · ${quantity(s.uses.length, "use")}</span></div>
    ${clusters}${edges || '<p class="hint">Groups appear when passages recur across search turns or earn enough helpful feedback.</p>'}
    ${weak.length ? `<details><summary>${quantity(weak.length, "weak automatic link")}</summary>${weak.map(renderEdge).join("")}</details>` : ""}
    <p class="hint">Top 3 L3 hits per turn · Automatic threshold ${s.policy.retrieval_min_support} · Feedback threshold ${min} · Support halves every ${s.policy.half_life_days} days.</p>${facts}`;
  const l = s.l1;
  $("s-l1").innerHTML = `<h3>Focus ${flags(l)}</h3>
    <div class="focus">${esc(l.content) || '<span class="hint">No focus set.</span>'} ${l.evidence.map(r => chip(r)).join("")}</div>
    <h3>Generated directory</h3>${l.directory.map(d => `<div class="dir">${withRefs(d)}</div>`).join("") ||
    '<p class="hint">Groups and topic entries appear here as L2 grows.</p>'}`;
}

function passageRow(p) {
  return `<article class="passage"><div>${chip(p.ref, "#" + p.index)} ${esc(p.exchange ? "Exchange" : p.speaker)} · ${p.start}–${p.end}
    ${p.consolidated ? " · Consolidated" : ""}</div>
    <p>${esc(p.text)}${p.text.length < p.end - p.start ? "…" : ""}</p>${evidenceButtons(p.ref)}</article>`;
}
function renderSources(rows, offset = 0) {
  const total = S.snap.counts.source || 0, next = offset + rows.length;
  $("sources").innerHTML = `<div class="row"><b>${total ? offset + 1 : 0}–${next} of ${total} sources</b>
    ${offset ? `<button data-sources="${Math.max(0,offset - S.snap.sourcePage)}">Previous</button>` : ""}
    ${next < total ? `<button data-sources="${next}">Next</button>` : ""}</div>` +
    rows.map(src => `<details><summary>${esc(src.title)} · ${quantity(src.size, "passage")} ${src.current ? "" : " · Historical"}</summary>
      ${chip(src.ref, "Read source")} ${esc(src.date)} · ${esc(src.fidelity)} · ${esc(src.media)}
      <p class="hint">${esc(src.origin)} ${src.replaces ? "replaces " + chip(src.replaces) : ""}</p>
      ${src.passages.map(passageRow).join("")}
      ${src.size > src.passages.length ? `<button data-more="${esc(src.ref)}" data-size="${src.size}" data-start="${src.passages.length}">More passages</button>` : ""}
    </details>`).join("");
  $("sources").scrollTop = 0;
}

function renderUses() {
  const s = S.snap;
  $("s-uses").innerHTML = `<p class="hint">Each completed request. Weight halves every ${s.policy.half_life_days} days of clock time.</p>` +
    (s.uses.map((u) => `<div class="card" data-ref="${esc(u.ref)}">
      <div class="card-top">${chip(u.ref)}<span class="muted">${esc(u.date)}</span><span class="grow"></span>
        <span>weight <b>${u.weight.toFixed(2)}</b></span>${bar(u.weight, 1)}</div>
      <div><span class="muted">helpful</span> ${u.helpful.map((r) => chip(r)).join("") || "—"}</div>
      <div><span class="muted">opened</span> ${u.looked_up.filter((r) => !u.helpful.includes(r)).map((r) => chip(r)).join("") || "—"}</div>
    </div>`).join("") || '<p class="muted">No uses recorded.</p>');
}

function renderGraph() {
  const s = S.snap;
  const e = S.search;
  const hits = new Set(e ? queryHits(e).filter(h => h.record.kind === "passage").map(h => h.record.ref) : []);
  const edges = s.edges.filter(x => x.uses.length || x.automatic?.strong);
  const nodes = [...new Set([...edges.flatMap((x) => [x.a, x.b]), ...[...hits].filter((r) => r.startsWith("ev:"))])];
  if (!nodes.length) {
    $("s-graph").innerHTML = '<p class="hint">Passages and links appear here after searches and feedback.</p>';
    return;
  }
  const W = 560, H = 440, cx = W / 2, cy = H / 2, R = Math.min(W, H) / 2 - 70;
  const clusterOf = {};
  s.clusters.forEach((c, i) => c.members.forEach((m) => (clusterOf[m] = i)));
  nodes.sort((a, b) => (clusterOf[a] ?? 99) - (clusterOf[b] ?? 99) || name(a).localeCompare(name(b)));
  const pos = Object.fromEntries(nodes.map((n, i) => {
    const t = (2 * Math.PI * i) / nodes.length - Math.PI / 2;
    return [n, [cx + R * Math.cos(t), cy + R * Math.sin(t), t]];
  }));
  const min = s.policy.min_support;
  const lines = edges.map((x) => {
    const [x1, y1] = pos[x.a], [x2, y2] = pos[x.b];
    const auto = x.automatic;
    const feedback = x.uses.length ? `Feedback ${x.support.toFixed(2)} (${x.promoted ? "in group" : x.strong ? "outside groups" : "needs " + min})` : "";
    const automatic = auto ? `Automatic ${auto.support.toFixed(2)} (${auto.grouped ? "in group" : auto.strong ? "outside groups" : "forming"})` : "";
    const style = auto?.strong ? "automatic" : x.promoted ? "promoted" : "forming";
    return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="${style}" stroke-width="${1 + 3 * Math.max(x.support, auto?.support || 0)}">
      <title>${esc(name(x.a))} ↔ ${esc(name(x.b))} · ${[feedback, automatic].filter(Boolean).join(" · ")}</title></line>
      <text x="${(x1 + x2) / 2}" y="${(y1 + y2) / 2 - 4}" class="w">${[x.uses.length ? x.support.toFixed(2) : "", auto?.support.toFixed(2)].filter(Boolean).join(" / ")}</text>`;
  }).join("");
  const dots = nodes.map((n) => {
    const [x, y, t] = pos[n];
    const anchor = Math.cos(t) > 0.2 ? "start" : Math.cos(t) < -0.2 ? "end" : "middle";
    const dx = Math.cos(t) * 12, dy = Math.sin(t) * 14 + 4;
    return `<g class="node ${hits.has(n) ? "hit" : ""}" data-ref="${esc(n)}">
      <circle cx="${x}" cy="${y}" r="8"><title>${esc(n)}</title></circle>
      <text x="${x + dx}" y="${y + dy}" text-anchor="${anchor}">${esc(name(n).length > 18 ? name(n).slice(0,14) + "…" + name(n).slice(-3) : name(n))}</text></g>`;
  }).join("");
  $("s-graph").innerHTML = `<p class="hint">Purple lines show automatic links, green shows grouped feedback, and gray shows other feedback. Orange nodes are current hits. Weak automatic links are listed under L2.</p>
    <svg viewBox="0 0 ${W} ${H}" class="graph">${lines}${dots}</svg>`;
  $("s-graph").querySelectorAll(".node").forEach((g) => (g.onclick = () => read({ ref: g.dataset.ref })));
}

function render(reloadSources) {
  const s = S.snap;
  $("mode").textContent = s.persistent ? "On disk · Writes saved" : (s.mode === "demo" ? "Sample chats" : "In memory");
  $("mode").classList.toggle("warn", s.persistent);
  $("reset").hidden = s.persistent;
  $("now").value = s.now;
  $("encoder").textContent = s.encoder;
  const f = $("f-search");
  if (!f.learn.dataset.initialized) {
    f.learn.defaultChecked = !s.persistent;
    f.learn.checked = f.learn.defaultChecked;
    f.learn.dataset.initialized = "true";
  }
  $("learning-note").textContent = s.persistent
    ? "When enabled, fetches save prompts, queries, candidates and delivered references to this database."
    : "When enabled, fetches keep prompts, queries, candidates and delivered references in memory until reset or shutdown.";
  f.semantic.disabled = !s.semantic;
  if (!s.semantic) f.semantic.checked = false;
  const report = s.imported;
  $("clean-import").hidden = s.persistent || !s.counts.source;
  $("destination").textContent = (s.persistent ? "This writes to your database." : "In memory until reset or shutdown.") +
    " Imports add to this archive. All connected tabs share the public records.";
  $("report").textContent = report ? Object.entries(report).map(([k,v]) => v + " " + k).join(" · ") : "";
  $("quick-read").innerHTML = [...new Set(["L1","L2",...s.states.map(x => "topic:" + x.topic),...s.clusters.map(c => c.ref)])].map(r => chip(r)).join("");
  if (reloadSources) renderSources(s.sources);
  if (!S.search) renderHits();
  renderLayers();
  if (document.querySelector('[data-pane="inspect"].on')) renderOp();
  if ($("s-graph").classList.contains("on")) renderGraph();
  if ($("s-uses").classList.contains("on")) renderUses();
  $("log").innerHTML = '<b>History</b>' + S.log.slice().reverse().map(e =>
    `<button class="${e.ok ? "" : "failed"}" data-inspect="${e.id}" title="${esc(opTitle(e))}">#${e.id} ${esc(opTitle(e))}</button>`
  ).join("") + (S.log.length ? "" : '<span class="hint">Select an operation here to inspect it.</span>');
}

function action(key) {
  if (key === "focus" && !$("f-focus").dataset.dirty) {
    $("f-focus").content.value = S.snap.l1.stored;
    $("f-focus").evidence.value = S.snap.l1.evidence.join("\n");
  }
  tab("action", key);
}
function wire() {
  const searchForm = $("f-search");
  searchForm.kind.onchange = updateQueryMode;
  $("new-conversation").onclick = () => {
    newConversation();
    searchForm.query.value = "";
    renderHits();
    if ($("s-graph").classList.contains("on")) renderGraph();
    searchForm.query.focus();
  };
  $("filters").onclick = () => {
    $("options").hidden = !$("options").hidden;
    $("filters").setAttribute("aria-expanded", !$("options").hidden);
  };
  $("close").onclick = () => $("reader").close();
  $("now").onchange = ev => ev.target.value && run("clock",{ date: ev.target.value });
  $("reset").onchange = ev => {
    const mode = ev.target.value;
    ev.target.value = "";
    if (mode && confirm("Replace this in-memory archive and clear its history for every tab?")) run("reset", {mode});
  };
  $("clean-import").onclick = async () => {
    if (confirm("Clear the in-memory archive and history for all tabs before choosing an export?") &&
        await run("reset", {mode:"empty"})) action("import");
  };
  $("f-focus").oninput = () => $("f-focus").dataset.dirty = "true";
  document.addEventListener("change", ev => {
    const ref = ev.target.dataset.helpful;
    if (!ref || !S.search || S.search.recorded) return;
    S.opened.add(ref);
    if (ev.target.checked) S.helpful.add(ref);
    else S.helpful.delete(ref);
    updateFeedback();
  });
  $("record-use").onclick = async () => {
    const query = S.search;
    if (!query || query.recorded) return;
    $("record-use").disabled = true;
    const e = await run("use", {question: query.params.query, looked_up: [...S.opened], helpful: [...S.helpful]});
    query.recorded = Boolean(e);
    updateFeedback();
    if (e) tab("store","layers");
  };
  document.addEventListener("submit", async ev => {
    ev.preventDefault();
    const f = ev.target, op = f.id.slice(2);
    const data = Object.fromEntries(new FormData(f));
    if (op === "search") return queryArchive();
    if (op === "read") return read({...data, history: f.history.checked});
    const button = f.querySelector(".primary");
    button.disabled = true;
    let entry;
    if (op === "import") {
      button.textContent = "Importing…";
      entry = await run("conversations", {}, data.file);
      button.textContent = "Import chats";
    } else {
      for (const field of ["evidence", "topics", "people"]) if (field in data) data[field] = lines(data[field]);
      entry = await run(op, data);
    }
    button.disabled = false;
    if (!entry) {
      if (op === "import") $("report").textContent = "Import interrupted. Complete chats may already be saved. Retry the export to resume.";
      return;
    }
    f.reset();
    delete f.dataset.dirty;
    tab("store","layers");
    if (op === "import") clearQuery();
    action("search");
    renderHits();
    toast(op === "import" ? `${entry.result.imported} chats added. See Import for details.` : "Saved");
  });
  document.addEventListener("click", async ev => {
    const button = ev.target.closest("button");
    const call = ev.target.closest(".call-line");
    if (call) call.parentElement.classList.toggle("open");
    if (!button) return;
    const d = button.dataset;
    if (d.tab) {
      const group = button.parentElement.dataset.group;
      if (group === "action") return action(d.tab);
      tab(group,d.tab);
      if (group === "store") render(false);
    }
    if (d.action) action(d.action);
    if (d.open) tab("store", d.open);
    if (d.query) {
      searchForm.kind.value = "fetch";
      updateQueryMode();
      searchForm.query.value = d.query;
      searchForm.requestSubmit();
    }
    if (d.days) run("clock", {days: Number(d.days)});
    if (d.ref) read({ref: d.ref, offset: Number(d.offset || 0)}, d.fetchId);
    if (d.expand) expand(button);
    if (d.focus || d.cite) {
      $("reader").close();
      const target = d.focus ? "focus" : "state";
      action(target);
      const f = $("f-" + target);
      f.evidence.value = [...new Set([...lines(f.evidence.value), d.focus || d.cite])].join("\n");
      f.dataset.dirty = "true";
    }
    if (d.inspect) {
      const e = S.log.find(e => e.id === Number(d.inspect));
      if (!e) return toast("This operation has left the history.");
      S.selected = e;
      tab("store","inspect");
      tab("op",d.view || (["fetch", "search"].includes(e.op) ? "ranking" : ["read", "expand"].includes(e.op) ? "result" : "changes"));
      renderOp();
    }
    try {
      if (d.sources) renderSources(await request("/api/sources?offset=" + d.sources), Number(d.sources));
      if (d.more) {
        button.disabled = true;
        const rows = await request("/api/passages?" + new URLSearchParams({source: d.more, offset: d.start}));
        button.insertAdjacentHTML("beforebegin", rows.map(passageRow).join(""));
        d.start = Number(d.start) + rows.length;
        if (!rows.length || Number(d.start) >= Number(d.size)) button.remove();
        button.disabled = false;
      }
    } catch (err) {
      button.disabled = false;
      toast(err.message);
    }
  });
}

wire();
connect();
