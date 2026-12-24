"use strict";
// Live inspector client. Every action posts one real operation; the server answers with the
// call trace, a ranking breakdown for searches, a diff and a fresh snapshot of the archive.

const $ = (id) => document.getElementById(id);
const S = { snap: null, log: [], selected: null, lastSearch: null };

const PARTS = [
  ["coverage", "query terms found in text or metadata"],
  ["lexical", "0.30 × keyword (FTS5/BM25) rank"],
  ["semantic", "0.90 × embedding similarity"],
  ["phrase", "0.40 if the whole query appears verbatim"],
  ["original", "0.12 for a passage or source"],
  ["verbatim", "0.12 if quotable verbatim"],
  ["state", "0.08 for a dated fact"],
];

// ---------------------------------------------------------------- helpers

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
function shortRef(ref) {
  const m = /^(ev|src|state|use|cluster):([0-9a-f]{6})[0-9a-f]*(:\d+)?$/.exec(ref);
  return m ? `${m[1]}:${m[2]}…${m[3] || ""}` : ref;
}
function name(ref) {
  return (S.snap && S.snap.labels[ref]) || shortRef(ref);
}
function chip(ref, extra = "") {
  return `<button type="button" class="ref ${extra}" data-ref="${esc(ref)}" title="${esc(ref)} — click to read">${esc(name(ref))}</button>`;
}
function lines(text) {
  return String(text || "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
}
function bar(value, max, threshold) {
  const pct = Math.max(0, Math.min(100, (100 * value) / (max || 1)));
  const tick = threshold ? `<i class="tick" style="left:${(100 * threshold) / (max || 1)}%" title="threshold ${threshold}"></i>` : "";
  return `<span class="bar"><b style="width:${pct}%"></b>${tick}</span>`;
}
function withRefs(text) {
  // Turn [ref] mentions inside generated lines into clickable chips.
  return esc(text).replace(/\[([^\]\s]{2,140})\]/g, (_, ref) => chip(ref.replace(/&amp;/g, "&")));
}
function toast(message) {
  const t = $("toast");
  t.textContent = message;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), 4000);
}

// ---------------------------------------------------------------- server

async function run(op, params = {}) {
  const response = await fetch("/api/op", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ op, params }),
  });
  const message = await response.json();
  if (!response.ok) {
    toast(message.error || "Request failed");
    return null;
  }
  receive(message, true);
  if (!message.entry.ok) toast(message.entry.error);
  return message.entry;
}

function receive(message, mine) {
  const entry = message.entry;
  if (entry.op === "reset") S.log = [];
  if (!S.log.some((e) => e.id === entry.id)) S.log.push(entry);
  S.snap = message.snapshot;
  if (mine || !S.selected || S.selected === S.log[S.log.length - 2]) S.selected = entry;
  if (entry.op === "search" && entry.ok) S.lastSearch = entry;
  renderAll();
}

function connect() {
  const source = new EventSource("/api/events");
  source.onopen = () => $("live").classList.add("up");
  source.onerror = () => $("live").classList.remove("up");
  source.onmessage = (event) => receive(JSON.parse(event.data), false);
}

// ---------------------------------------------------------------- header

function renderHeader() {
  const s = S.snap;
  $("now").value = s.now;
  $("policy").innerHTML = `half-life <b>${s.policy.half_life_days}d</b> · promote at <b>${s.policy.min_support}</b> · ${esc(s.encoder)}`;
  const c = s.counts;
  $("counts").innerHTML = ["source", "passage", "state", "use"].map((k) => `<span>${c[k] || 0} ${k}s</span>`).join("") +
    `<span>${s.clusters.length} clusters</span>`;
  const sel = $("replaces");
  sel.innerHTML = `<option value="">—</option>` + s.sources.filter((x) => x.current)
    .map((x) => `<option value="${esc(x.ref)}">${esc(x.title)} (${x.date})</option>`).join("");
  $("quick-read").innerHTML = ["L1", "L2", ...new Set(s.states.map((x) => "topic:" + x.topic)), ...s.clusters.map((x) => x.ref)]
    .map((r) => chip(r)).join("");
}

// ---------------------------------------------------------------- operation panel

function opTitle(e) {
  const p = e.params || {};
  const detail = p.query || p.ref || p.question || p.title || p.content || (p.days ? `+${p.days} days` : p.date) || p.mode || "";
  return `${e.op}${detail ? " · " + String(detail).slice(0, 48) : ""}`;
}

function renderOp() {
  const e = S.selected;
  if (!e) return;
  $("op-head").innerHTML = `<b>#${e.id} ${esc(opTitle(e))}</b>
    <span class="${e.ok ? "ok" : "err"}">${e.ok ? "ok" : esc(e.error)}</span>
    <span>${e.ms.toFixed(1)} ms</span><span>${e.trace.sqlCount} SQL</span>
    <span>${e.touched.length} records touched</span><span>clock ${e.now}</span>`;
  $("op-head").classList.remove("muted");
  renderCalls(e);
  renderRanking(e);
  renderChanges(e);
  $("result").textContent = e.ok ? JSON.stringify(e.result, null, 2) : (e.traceback || e.error);
}

function renderCalls(e) {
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
  if (e.op !== "search") {
    el.innerHTML = `<p class="hint">Ranking appears for search operations.</p>`;
    return;
  }
  if (!e.scores.length) {
    el.innerHTML = `<p class="hint">No scored candidates — an exact ref, a cluster query, or nothing matched.</p>`;
    return;
  }
  const max = Math.max(...e.scores.map((r) => r.total), 1);
  const legend = PARTS.map(([k, d], i) => `<span title="${esc(d)}"><i class="p${i}"></i>${k}</span>`).join("");
  el.innerHTML = `<p class="hint">Every candidate from keyword and vector retrieval, scored by
    <code>coverage + .30·lexical + .90·semantic + .40·phrase + .12·original + .12·verbatim + .08·state</code>.
    The top ${esc(e.params.limit || 5)} are returned; ties break by date.</p>
    <div class="parts-legend">${legend}</div>
    <table class="rank"><thead><tr><th>#</th><th>candidate</th><th>score</th><th>breakdown</th><th>raw lex / sim</th></tr></thead><tbody>
    ${e.scores.map((r, i) => `<tr class="${r.returned ? "returned" : ""}">
      <td>${i + 1}</td><td>${chip(r.ref)}</td><td><b>${r.total.toFixed(3)}</b></td>
      <td><span class="stack">${PARTS.map(([k], j) => r.parts[k] > 0 ? `<i class="p${j}" style="width:${(100 * r.parts[k]) / max}%" title="${k} ${r.parts[k].toFixed(3)}"></i>` : "").join("")}</span></td>
      <td class="muted">${r.lexical.toFixed(2)} / ${r.similarity.toFixed(2)}</td></tr>`).join("")}
    </tbody></table>`;
}

function renderChanges(e) {
  $("changes").innerHTML = e.changes.length
    ? e.changes.map((c) => `<div class="change ${c.kind}"><span class="kind">${c.kind}</span><span>${esc(c.text)}</span>
        <div>${c.refs.slice(0, 8).map((r) => chip(r)).join("")}</div></div>`).join("")
    : `<p class="hint">No change to the archive. Reads and searches never write; the only side
        effects are uses, facts, focus, ingests and the clock.</p>`;
}

// ---------------------------------------------------------------- search hits + feedback

function renderHits() {
  const e = S.lastSearch;
  const el = $("hits");
  if (!e) { el.innerHTML = ""; return; }
  const scores = Object.fromEntries(e.scores.map((r) => [r.ref, r]));
  const card = (hit, suggestion) => {
    const r = hit.record;
    const sc = scores[r.ref];
    const pickable = !r.ref.startsWith("cluster:");
    return `<div class="hit-card ${suggestion ? "suggested" : ""}" data-ref="${esc(r.ref)}">
      <div class="hit-top">${chip(r.ref)}<span class="muted">${esc(r.kind)} · ${esc(r.date || "")}</span>
        ${(r.flags || []).map((f) => `<span class="flag ${f}">${f}</span>`).join("")}
        <span class="grow"></span>${sc ? `<b>${sc.total.toFixed(2)}</b>` : ""}
        ${pickable ? `<label class="helpful"><input type="checkbox" value="${esc(r.ref)}"> helpful</label>` : ""}</div>
      ${suggestion ? `<div class="reason">${withRefs(hit.reason)}</div>` : ""}
      <div class="text">${esc(r.content.replace(/\s+/g, " ").slice(0, 260))}</div></div>`;
  };
  const direct = e.result.direct || [];
  el.innerHTML = `<div class="hits-head">${direct.length} direct ${direct.length === 1 ? "hit" : "hits"} for “${esc(e.params.query)}”</div>` +
    direct.map((h) => card(h, false)).join("") +
    (e.result.suggestion ? `<div class="hits-head">Learned suggestion</div>` + card(e.result.suggestion, true) : "") +
    (direct.length ? `<div class="row"><button type="button" id="record-use" class="primary">Record use: mark ticked results helpful</button></div>
      <p class="hint">All shown results count as looked up. Ticked ones are reinforced together.</p>` : "");
  const btn = $("record-use");
  if (btn) btn.onclick = () => {
    const shown = [...el.querySelectorAll(".hit-card")].map((c) => c.dataset.ref).filter((r) => !r.startsWith("cluster:"));
    const helpful = [...el.querySelectorAll(".helpful input:checked")].map((i) => i.value);
    run("use", { question: e.params.query, looked_up: shown, helpful });
  };
}

// ---------------------------------------------------------------- archive panel

function renderL1() {
  const l1 = S.snap.l1;
  $("s-l1").innerHTML = `<h3>Stored focus ${chip("L1")}</h3>
    <div class="box">${esc(l1.stored) || '<span class="muted">empty</span>'}</div>
    ${l1.content !== l1.stored ? `<p class="flag stale">Shown as: ${esc(l1.content)}</p>` : ""}
    ${l1.evidence.length ? `<p>Linked: ${l1.evidence.map((r) => chip(r)).join("")}</p>` : ""}
    <h3>Directory generated on read <span class="muted">(clusters and latest fact per topic, within the token budget)</span></h3>
    ${l1.directory.length ? l1.directory.map((d) => `<div class="dir">${withRefs(d)}</div>`).join("") : '<p class="muted">Nothing promoted yet.</p>'}`;
}

function renderL2() {
  const s = S.snap;
  const min = s.policy.min_support;
  const max = Math.max(min * 2, ...s.edges.map((e) => e.support), ...s.clusters.map((c) => c.strength));
  const clusters = s.clusters.map((c) => `<div class="card" data-ref="${esc(c.ref)}">
      <div class="card-top">${chip(c.ref)}<span class="grow"></span><span>strength <b>${c.strength.toFixed(2)}</b></span>${bar(c.strength, max, min)}</div>
      <div>${c.members.map((m) => chip(m)).join("")}</div>
      <div class="muted">${c.uses.length} supporting uses · last ${c.last}</div></div>`).join("");
  const edges = s.edges.map((e) => `<div class="edge ${e.promoted ? "promoted" : "forming"}" data-ref="${esc(e.a)}|${esc(e.b)}">
      ${chip(e.a)}<span>↔</span>${chip(e.b)}<span class="grow"></span>
      <span class="muted">${e.uses.length} use${e.uses.length > 1 ? "s" : ""}</span>
      <b>${e.support.toFixed(2)}</b>${bar(e.support, max, min)}
      <span class="badge">${e.promoted ? "promoted" : "forming"}</span></div>`).join("");
  const topics = {};
  s.states.forEach((x) => (topics[x.topic] ||= []).push(x));
  const facts = Object.entries(topics).map(([topic, rows]) => `<h4>${chip("topic:" + topic)}</h4>
      <table class="facts">${rows.map((x) => `<tr data-ref="${esc(x.ref)}" class="${x.flags.includes("historical") ? "old" : ""}">
        <td>${esc(x.item)} · ${esc(x.fact)}</td><td>${chip(x.ref)}</td><td class="date">${esc(x.date)}</td>
        <td>${x.flags.map((f) => `<span class="flag ${f}">${f}</span>`).join("")}</td>
        <td>${x.evidence.map((r) => chip(r)).join("")}</td></tr>`).join("")}</table>`).join("");
  $("s-l2").innerHTML = `<h3>Clusters <span class="muted">(connected passages whose links reached ${min})</span></h3>
    ${clusters || '<p class="muted">None yet. Mark two passages helpful together on two requests.</p>'}
    <h3>Links <span class="muted">(pairs co-marked helpful; support = Σ 0.5^(age / ${s.policy.half_life_days}d))</span></h3>
    ${edges || '<p class="muted">No feedback recorded.</p>'}
    <h3>Dated facts</h3>${facts || '<p class="muted">No facts written.</p>'}`;
}

function renderL3() {
  const s = S.snap;
  $("s-l3").innerHTML = s.sources.map((src) => `<details class="source ${src.current ? "" : "old"}" data-ref="${esc(src.ref)}" open>
      <summary>${chip(src.ref)} <span class="muted">${esc(src.date)} · ${esc(src.media)} · ${esc(src.fidelity)}
        ${src.topics.length ? "· " + src.topics.map(esc).join(", ") : ""}</span>
        ${src.current ? "" : '<span class="flag historical">historical</span>'}
        ${src.replaces ? `<span class="muted">replaces</span> ${chip(src.replaces)}` : ""}</summary>
      ${src.passages.map((p) => `<div class="passage ${p.current ? "" : "old"}" data-ref="${esc(p.ref)}">
        <span class="idx">#${p.index}</span>
        <span class="text"><b>${esc(p.speaker)}</b> ${esc(p.text.replace(/^\s*(\[[^\]]*\]\s*)?[^:\n]{1,48}:\s/, ""))}</span>
        <button type="button" class="mini" data-cite="${esc(p.ref)}" title="Add to the Fact or Feedback evidence">cite</button>
        <button type="button" class="mini" data-links="${esc(p.ref)}" title="Read learned links">links</button>
      </div>`).join("")}
    </details>`).join("") || '<p class="muted">Archive is empty. Use Ingest.</p>';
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
  const e = S.selected;
  const hits = new Set(e && e.op === "search" && e.ok ? (e.result.direct || []).map((h) => h.record.ref) : []);
  const nodes = [...new Set([...s.edges.flatMap((x) => [x.a, x.b]), ...[...hits].filter((r) => r.startsWith("ev:"))])];
  if (!nodes.length) {
    $("s-graph").innerHTML = '<p class="hint">The graph shows passages connected by feedback and the latest search hits. Nothing yet.</p>';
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
  const lines = s.edges.map((x) => {
    const [x1, y1] = pos[x.a], [x2, y2] = pos[x.b];
    return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="${x.promoted ? "promoted" : "forming"}" stroke-width="${1 + 3 * x.support}">
      <title>${esc(name(x.a))} ↔ ${esc(name(x.b))}: ${x.support.toFixed(2)} (${x.promoted ? "promoted" : "needs " + min})</title></line>
      <text x="${(x1 + x2) / 2}" y="${(y1 + y2) / 2 - 4}" class="w">${x.support.toFixed(2)}</text>`;
  }).join("");
  const dots = nodes.map((n) => {
    const [x, y, t] = pos[n];
    const anchor = Math.cos(t) > 0.2 ? "start" : Math.cos(t) < -0.2 ? "end" : "middle";
    const dx = Math.cos(t) * 12, dy = Math.sin(t) * 14 + 4;
    return `<g class="node ${hits.has(n) ? "hit" : ""}" data-ref="${esc(n)}">
      <circle cx="${x}" cy="${y}" r="8"><title>${esc(n)}</title></circle>
      <text x="${x + dx}" y="${y + dy}" text-anchor="${anchor}">${esc(name(n))}</text></g>`;
  }).join("");
  $("s-graph").innerHTML = `<p class="hint">Solid: promoted links (support ≥ ${min}). Dashed: forming. Width follows support. Filled orange: hits of the selected search. Click a node to read it.</p>
    <svg viewBox="0 0 ${W} ${H}" class="graph">${lines}${dots}</svg>`;
  $("s-graph").querySelectorAll(".node").forEach((g) => (g.onclick = () => run("read", { ref: g.dataset.ref })));
}

function highlight() {
  const e = S.selected;
  document.querySelectorAll(".store [data-ref]").forEach((el) => el.classList.remove("hit", "new", "touched"));
  if (!e) return;
  const hits = new Set();
  if (e.op === "search" && e.ok) {
    (e.result.direct || []).forEach((h) => hits.add(h.record.ref));
    if (e.result.suggestion) hits.add(e.result.suggestion.record.ref);
  } else if (e.op === "read" && e.ok) hits.add(e.result.record.ref);
  const added = new Set(e.changes.flatMap((c) => c.refs));
  const touched = new Set(e.touched);
  document.querySelectorAll(".store [data-ref]").forEach((el) => {
    const refs = el.dataset.ref.split("|");
    if (refs.some((r) => hits.has(r))) el.classList.add("hit");
    else if (refs.length > 1 ? refs.every((r) => added.has(r)) : added.has(refs[0])) el.classList.add("new");
    else if (refs.some((r) => touched.has(r))) el.classList.add("touched");
  });
}

function renderLog() {
  $("log").innerHTML = S.log.slice().reverse().map((e) =>
    `<button class="entry ${e.ok ? "" : "failed"} ${S.selected && S.selected.id === e.id ? "on" : ""}" data-id="${e.id}"
      title="${esc(opTitle(e))}">#${e.id} ${esc(opTitle(e))}<small>${e.ms.toFixed(1)} ms · ${e.changes.length} Δ</small></button>`).join("") ||
    `<span class="muted">History of operations appears here.</span>`;
}

function renderAll() {
  if (!S.snap) return;
  renderHeader();
  renderOp();
  renderHits();
  renderL1();
  renderL2();
  renderL3();
  renderUses();
  renderGraph();
  highlight();
  renderLog();
}

// ---------------------------------------------------------------- wiring

function formData(form) {
  const data = {};
  for (const el of form.elements) {
    if (!el.name) continue;
    data[el.name] = el.type === "checkbox" ? el.checked : el.value.trim();
  }
  return data;
}

function tabs() {
  document.querySelectorAll("nav.tabs").forEach((nav) => {
    nav.addEventListener("click", (ev) => {
      const b = ev.target.closest("button[data-tab]");
      if (!b) return;
      showTab(nav, b.dataset.tab);
    });
  });
}
function showTab(nav, tab) {
  nav.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x.dataset.tab === tab));
  nav.parentElement.querySelectorAll(":scope > .pane").forEach((p) => p.classList.toggle("on", p.dataset.pane === tab));
}
function actionTab(tab) {
  showTab(document.querySelector('nav[data-group="action"]'), tab);
}

function wire() {
  tabs();
  $("f-search").onsubmit = (ev) => {
    ev.preventDefault();
    const d = formData(ev.target);
    run("search", { query: d.query, limit: Number(d.limit) || 5, kind: d.kind || null, as_of: d.as_of || null,
      semantic: d.semantic, suggest: d.suggest, history: d.history });
  };
  $("f-read").onsubmit = (ev) => {
    ev.preventDefault();
    const d = formData(ev.target);
    run("read", { ref: d.ref, as_of: d.as_of || null, history: d.history });
  };
  $("f-use").onsubmit = (ev) => {
    ev.preventDefault();
    const d = formData(ev.target);
    run("use", { question: d.question, looked_up: lines(d.looked_up), helpful: lines(d.helpful) });
  };
  $("f-ingest").onsubmit = async (ev) => {
    ev.preventDefault();
    const d = formData(ev.target);
    const e = await run("ingest", { title: d.title, date: d.date || null, content: ev.target.content.value,
      topics: lines(d.topics), people: lines(d.people), media: d.media, fidelity: d.fidelity, replaces: d.replaces || null });
    if (e && e.ok) ev.target.reset();
  };
  $("f-state").onsubmit = (ev) => {
    ev.preventDefault();
    const d = formData(ev.target);
    run("state", { content: d.content, topic: d.topic, item: d.item, fact: d.fact, date: d.date || null, evidence: lines(d.evidence) });
  };
  $("f-focus").onsubmit = (ev) => {
    ev.preventDefault();
    const d = formData(ev.target);
    run("focus", { content: ev.target.content.value, evidence: lines(d.evidence) });
  };
  $("example").onclick = () => {
    const f = $("f-ingest");
    f.title.value = "Launch update";
    f.topics.value = "Launch";
    f.people.value = "Ada, Noor";
    f.content.value = "Ada: The launch moves to March 19 because Pier 9 double-booked.\n" +
      "Noor: Guests can still take the ferry, the last crossing is at 23:00.\n" +
      "Ada: Keep the live stream, the budget stays at 45,000 euros.";
  };
  document.querySelectorAll(".clock button").forEach((b) => (b.onclick = () => run("clock", { days: Number(b.dataset.days) })));
  $("now").onchange = (ev) => ev.target.value && run("clock", { date: ev.target.value });
  $("reset-seed").onclick = () => run("reset", { mode: "seed" });
  $("reset-empty").onclick = () => run("reset", { mode: "empty" });

  document.body.addEventListener("click", (ev) => {
    const ref = ev.target.closest("button.ref");
    if (ref) {
      ev.preventDefault();
      run("read", { ref: ref.dataset.ref });
      return;
    }
    const cite = ev.target.closest("[data-cite]");
    if (cite) {
      const active = document.querySelector('nav[data-group="action"] .on').dataset.tab;
      const form = active === "use" ? $("f-use") : active === "focus" ? $("f-focus") : $("f-state");
      const field = active === "use" ? form.helpful : form.evidence;
      if (active === "use" && !lines(form.looked_up.value).includes(cite.dataset.cite))
        form.looked_up.value = [...lines(form.looked_up.value), cite.dataset.cite].join("\n");
      if (!lines(field.value).includes(cite.dataset.cite)) field.value = [...lines(field.value), cite.dataset.cite].join("\n");
      if (!["use", "focus", "state"].includes(active)) actionTab("state");
      toast(`Added ${name(cite.dataset.cite)} to ${active === "use" ? "Feedback" : active === "focus" ? "Focus" : "Fact"} evidence`);
      return;
    }
    const links = ev.target.closest("[data-links]");
    if (links) {
      run("read", { ref: "links:" + links.dataset.links });
      return;
    }
    const entry = ev.target.closest("#log .entry");
    if (entry) {
      S.selected = S.log.find((e) => e.id === Number(entry.dataset.id));
      renderAll();
    }
    const call = ev.target.closest(".call-line");
    if (call) call.parentElement.classList.toggle("open");
  });
}

async function start() {
  wire();
  const response = await fetch("/api/state");
  const data = await response.json();
  S.snap = data.snapshot;
  S.log = data.log;
  S.selected = S.log[S.log.length - 1] || null;
  S.lastSearch = [...S.log].reverse().find((e) => e.op === "search" && e.ok) || null;
  renderAll();
  connect();
}

start();
