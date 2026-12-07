// The page: a list of the brief's requirements, and the evidence of the one selected.

import { Run, config } from "./api.js";
import { CHECKS } from "./checks.js";

const STORE = "uniblox-review-results";
const results = load(); // check id → {verdict, at, requests, facts, error}
let selected = location.hash.slice(1) || CHECKS[0].id;
let running = null; // id of the check in progress

const $ = (id) => document.getElementById(id);
const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

// Results are kept in this browser only, so a reload does not lose them.
function load() {
  try {
    return JSON.parse(localStorage.getItem(STORE)) ?? {};
  } catch {
    return {};
  }
}
function save() {
  try {
    localStorage.setItem(STORE, JSON.stringify(results));
  } catch {
    // Storage full or blocked: the results still show until the page is closed.
  }
}

async function runCheck(check) {
  running = check.id;
  render();
  const run = new Run();
  let error = null;
  try {
    await check.run(run);
  } catch (e) {
    error = e.message;
  }
  results[check.id] = {
    verdict: error || run.failed ? "failed" : "held",
    at: new Date().toLocaleTimeString(),
    requests: run.requests,
    facts: run.facts,
    error,
  };
  running = null;
  save();
  render();
}

async function runAll() {
  for (const check of CHECKS) {
    selected = check.id;
    await runCheck(check);
  }
}

// ---- Rendering ----

const VERDICT = {
  held: ["HELD", "var(--good)"],
  failed: ["FAILED", "var(--bad)"],
  running: ["RUNNING", "var(--ink)"],
  none: ["—", "var(--ink-muted)"],
};

function verdictOf(id) {
  if (running === id) return "running";
  return results[id]?.verdict ?? "none";
}

function render() {
  const held = CHECKS.filter((c) => verdictOf(c.id) === "held").length;
  const failed = CHECKS.filter((c) => verdictOf(c.id) === "failed").length;
  $("summary").textContent = `${held} of ${CHECKS.length} held · ${failed} failed · ${CHECKS.length - held - failed} not run`;
  $("run-all").disabled = running !== null;
  renderList();
  renderDetail(CHECKS.find((c) => c.id === selected) ?? CHECKS[0]);
}

function renderList() {
  let html = "";
  let group = null;
  for (const check of CHECKS) {
    if (check.group !== group) {
      group = check.group;
      html += `<li class="group label">${esc(group)}</li>`;
    }
    const [word, color] = VERDICT[verdictOf(check.id)];
    html += `<li><a href="#${check.id}" class="req${check.id === selected ? " on" : ""}">
      <span class="verdict" style="color:${color}">${word}</span><span>${esc(check.title)}</span></a></li>`;
  }
  $("list").innerHTML = html;
}

function renderDetail(check) {
  const result = results[check.id];
  const verdict = verdictOf(check.id);
  const [word, color] = VERDICT[verdict];
  let html = `
    <section class="box hero">
      <span class="label muted">${esc(check.group)} · from the brief</span>
      <h2>${esc(check.title)}</h2>
      <p class="small muted">What Run does: ${esc(check.what)}</p>
      <div class="actions">
        <button id="run-one" class="btn" ${running ? "disabled" : ""}>${result ? "Run again" : "Run"}</button>
        ${verdict === "none" ? "" : `<span class="pill" style="color:${color}">${word}${result && verdict !== "running" ? ` · ${esc(result.at)}` : ""}</span>`}
      </div>
    </section>`;
  if (result && verdict !== "running") {
    if (result.error) {
      html += `<section class="box alert"><span class="label" style="color:var(--bad)">Stopped</span><p class="small">${esc(result.error)}</p></section>`;
    }
    html += renderFacts(result.facts) + renderRequests(result.requests);
  }
  html += `
    <section class="box pad">
      <span class="label">Backed by</span>
      <p class="small">Test: <code>${esc(check.test)}</code></p>
      <p class="small">Why: <code>DECISIONS.md</code> · ${esc(check.why)}</p>
    </section>`;
  $("detail").innerHTML = html;
  $("run-one").onclick = () => runCheck(check);
}

function renderFacts(facts) {
  if (!facts.length) return "";
  const rows = facts
    .map((f) => {
      const mark = f.ok === true ? "✓" : f.ok === false ? "✗" : "·";
      const color = f.ok === true ? "var(--good)" : f.ok === false ? "var(--bad)" : "var(--ink-muted)";
      return `<div class="fact"><span>${esc(f.label)}</span><span>${esc(f.value)}</span><span style="color:${color};font-weight:700">${mark}</span></div>`;
    })
    .join("");
  return `<section class="box pad"><span class="label">What was checked</span>${rows}</section>`;
}

function renderRequests(requests) {
  const setup = requests.filter((q) => q.setup);
  const shown = requests.filter((q) => !q.setup);
  let html = "";
  let batch = null;
  for (const q of shown) {
    if (q.batch !== batch) {
      batch = q.batch;
      if (batch) html += `<div class="batch label">Sent together · ${esc(batch)}</div>`;
    }
    html += requestRow(q);
  }
  const folded = setup.length
    ? `<details class="setup"><summary class="small">${setup.length} setup requests (carts, stock, coupons)</summary>${setup.map(requestRow).join("")}</details>`
    : "";
  return `<section class="box"><div class="pad label">Requests</div>${html}${folded}</section>`;
}

function requestRow(q) {
  const ok = q.status < 400;
  const error = q.json?.error;
  const summary = error ? `${error.code} · ${JSON.stringify(error.details)}` : JSON.stringify(q.json);
  return `<div class="request">
    <span class="status" style="color:${ok ? "var(--good)" : "var(--bad)"}">${q.status ?? "…"}</span>
    <div><div class="small"><b>${esc(q.method)} ${esc(q.path)}</b>${q.body === undefined ? "" : ` ${esc(JSON.stringify(q.body))}`} <span class="muted">${q.ms ?? ""} ms</span></div>
    <pre>${esc(summary)}</pre></div></div>`;
}

// ---- Start ----

window.addEventListener("hashchange", () => {
  selected = location.hash.slice(1);
  render();
});
$("run-all").onclick = runAll;
$("clear").onclick = () => {
  for (const id of Object.keys(results)) delete results[id];
  save();
  render();
};
config(new Run())
  .then((c) => {
    $("rule").textContent = `Coupon rule on this server: n = ${c.coupon_every_n}, x = ${c.coupon_percent_x}. Every ${c.coupon_every_n} placed orders earn one coupon for ${c.coupon_percent_x}% off.`;
  })
  .catch(() => {
    $("rule").textContent = "The API did not answer. Start it with make dev, then reload.";
  });
render();
