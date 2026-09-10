// MFT — arbitrage sheet.
// The arbitrage workspace as a standalone page: the universe="arbitrage"
// funnels (share-class spreads, disclosed-link pairs), the AI triage over
// their candidates, and the arbitrage theses those triages produced. The
// source registry owns the split — another arbitrage funnel registered
// server-side shows up here unchanged. Like the currencies sheet it shares
// the terminal's stylesheet and its localStorage session (mft_token) but
// none of the SPA's code; anything that needs the full terminal — a stock
// page, a thesis's spine — deep-links back into it (/#stock=…, /#thesis=…).
const API = "";
const token = localStorage.getItem("mft_token") || null;

const $ = (id) => document.getElementById(id);
function setStatus(msg) { const s = $("status"); if (s) s.textContent = msg; }

async function api(path, { method = "GET", body } = {}) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  let payload;
  if (body) {
    payload = JSON.stringify(body);
    headers["Content-Type"] = "application/json";
  }
  const res = await fetch(API + path, { method, headers, body: payload });
  if (res.status === 401) throw new Error("Session expired — sign in on the terminal, then reload this sheet");
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

const cls = (x) => (x >= 0 ? "pos" : "neg");
const fmtPct = (x, sign) => { const s = (x * 100).toFixed(1) + "%"; return sign && x >= 0 ? "+" + s : s; };
const fmt$ = (x) => "$" + Math.round(x).toLocaleString("en-US");

// The terminal honours /#stock=SYM and /#thesis=ID on load, so a click here
// lands on the full stock page or thesis spine over there.
const openInTerminal = (hash) => window.open("/#" + hash, "_blank", "noopener");

// ---------- sources & params ----------
let arbSources = null;

function arbSource() {
  if (!arbSources) return null;
  return arbSources.sources.find((s) => s.name === $("arb-source").value) || null;
}

async function arbLoadSources() {
  try {
    arbSources = await api("/api/theses/triage/sources?universe=arbitrage");
  } catch (e) {
    $("arb-cand-note").textContent = e.message;
    return;
  }
  $("arb-source").innerHTML = arbSources.sources.map((s) =>
    `<option value="${escapeHtml(s.name)}"${s.name === arbSources.default ? " selected" : ""}>${
      escapeHtml(s.label)}</option>`).join("");
  $("arb-source").onchange = arbRenderSource;
  arbRenderSource();
}

function arbRenderSource() {
  const src = arbSource();
  if (!src) {
    $("arb-cand-note").textContent = "No arbitrage idea sources are registered.";
    return;
  }
  $("arb-cand-note").textContent = src.scope;
  $("arb-params").innerHTML = Object.entries(src.params || {}).map(([name, spec]) => {
    const id = `arb-p-${name}`;
    const label = escapeHtml(name.replace(/_/g, " "));
    const title = escapeHtml(spec.help || "");
    if (spec.kind === "bool") {
      return `<label class="panel-note" style="margin-left:0" title="${title}">
        <input type="checkbox" id="${id}"${spec.default ? " checked" : ""} /> ${label}</label>`;
    }
    const bounds = (spec.min == null ? "" : ` min="${spec.min}"`) +
                   (spec.max == null ? "" : ` max="${spec.max}"`);
    return `<label class="panel-note" style="margin-left:0" title="${title}">${label}
      <input type="${spec.kind === "str" ? "text" : "number"}" id="${id}" class="mono"
        style="width:120px;margin-left:6px"
        value="${spec.default == null ? "" : escapeHtml(String(spec.default))}"${bounds} /></label>`;
  }).join("");
  $("arb-cand-warn").innerHTML = "";
  $("arb-cands").innerHTML = `<div class="empty">Press “Scan the spreads” to run this funnel.</div>`;
}

function arbParams() {
  const src = arbSource();
  const qs = new URLSearchParams();
  if (!src) return qs;
  qs.set("source", src.name);
  for (const [name, spec] of Object.entries(src.params || {})) {
    const el = $(`arb-p-${name}`);
    if (!el) continue;
    qs.set(name, spec.kind === "bool" ? String(el.checked) : el.value);
  }
  return qs;
}

async function arbTriageStatus() {
  const note = $("arb-triage-note");
  const btn = $("arb-triage-run");
  try {
    const s = await api("/api/theses/triage/status");
    btn.disabled = !s.enabled;
    note.textContent = s.enabled ? `model: ${s.model || "ready"}` : (s.reason || "switched off");
  } catch (e) {
    btn.disabled = true;
    note.textContent = e.message;
  }
}

// ---------- candidate table ----------
//: Funnel fields that arrive as fractions of one and read as percentages.
//: Covers both arbitrage funnels: the share-class premiums and moves, and the
//: linked-pair recent moves. exposure_pct is already in percent units upstream.
const ARB_PERCENT_COLUMNS = new Set([
  "premium_now", "premium_typical",
  "rich_move", "cheap_move", "recent_move", "mover_move",
]);
const ARB_MONEY = /(^|_)(value|amount|amount_floor|usd)$/;

function arbCell(column, value) {
  if (value == null || value === "") return `<td class="dim"></td>`;
  // Scales and ranks, not directions: percent-formatted but never signed red/green.
  if (column === "percentile" || column === "premium_sigma") {
    return `<td class="num">${fmtPct(value)}</td>`;
  }
  if (ARB_PERCENT_COLUMNS.has(column)) {
    return `<td class="num ${cls(value)}">${fmtPct(value, true)}</td>`;
  }
  if (typeof value === "boolean") return `<td>${value ? "yes" : "no"}</td>`;
  if (typeof value === "number") {
    return `<td class="num">${ARB_MONEY.test(column) ? fmt$(value) : value.toLocaleString()}</td>`;
  }
  // Families are written machine-side (board_backed_strategic); everything else
  // is a name or a date and must survive intact.
  const text = column === "family" ? String(value).replace(/_/g, " ") : String(value);
  return `<td class="${column === "symbol" ? "mono" : "dim"}">${escapeHtml(text)}</td>`;
}

async function arbRunCandidates() {
  const src = arbSource();
  if (!src) return;
  const box = $("arb-cands");
  box.innerHTML = `<div class="empty">Scanning… the pair funnel reads EDGAR and can take minutes on a cold cache.</div>`;
  $("arb-cand-warn").innerHTML = "";
  setStatus("ARBITRAGE: SCANNING");
  try {
    // The funnel is a registry command, so it takes the source's params but
    // not the source name itself.
    const qs = arbParams();
    qs.delete("source");
    const d = await api(`/api/v1${src.command}?${qs}`);
    if (d.warnings && d.warnings.length)
      $("arb-cand-warn").innerHTML = `<div class="explain">${escapeHtml(d.warnings[0])}</div>`;
    const rows = d.results || [];
    if (!rows.length) {
      box.innerHTML = `<div class="empty">Nothing sits outside its history.</div>`;
      setStatus("ARBITRAGE: NO CANDIDATES");
      return;
    }

    // Columns are whatever this source emitted — the scanner already decided
    // what is worth showing, so a new funnel needs no table of its own.
    const cols = Object.keys(rows[0]).filter((c) => c !== "action");
    box.innerHTML = `<table><thead><tr>` +
      cols.map((c) => `<th${typeof rows[0][c] === "number" ? ` class="num"` : ""}>${
        escapeHtml(c.replace(/_/g, " "))}</th>`).join("") +
      `</tr></thead><tbody>` +
      rows.map((r) => `<tr class="clickrow" data-sym="${escapeHtml(r.symbol || "")}">` +
        cols.map((c) => arbCell(c, r[c])).join("") + `</tr>`).join("") +
      `</tbody></table>`;
    box.querySelectorAll("tr.clickrow").forEach((tr) => {
      if (!tr.dataset.sym) return;
      tr.style.cursor = "pointer";
      tr.onclick = () => openInTerminal("stock=" + encodeURIComponent(tr.dataset.sym));
    });
    setStatus("ARBITRAGE: " + rows.length + " CANDIDATES");
  } catch (e) {
    box.innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- triage & deep dive ----------
async function arbTriageRun() {
  const box = $("arb-triage");
  const btn = $("arb-triage-run");
  btn.disabled = true;
  box.innerHTML = `<div class="empty">Running the funnel and asking whether each spread has an explanation… one call, but it reads every card.</div>`;
  setStatus("ARBITRAGE: TRIAGE");
  try {
    const d = await api(`/api/theses/triage?${arbParams()}`, { method: "POST" });
    arbRenderTriage(d);
    setStatus("ARBITRAGE: TRIAGE READY");
  } catch (e) {
    box.innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
  btn.disabled = false;
}

function arbRenderTriage(d) {
  const box = $("arb-triage");
  const cands = d.candidates || [];
  if (!cands.length) {
    box.innerHTML = `<div class="empty">${escapeHtml(
      d.note || "The model promoted nothing — which is a valid answer.")}</div>`;
    return;
  }
  const ran = arbSources && arbSources.sources.find((s) => s.name === d.source);
  const srcTag = (leg) => leg.source === "world_knowledge"
    ? `<span class="badge">needs verifying</span>` : `<span class="dim">from the data</span>`;
  box.innerHTML =
    `<div class="explain">${ran ? `<strong>${escapeHtml(ran.label)}</strong> · ` : ""}${
      escapeHtml(d.disclaimer || "")}</div>` +
    cands.map((c, i) => `
      <div class="panel" style="margin-top:10px">
        <div class="panel-h">
          <span class="mono">${escapeHtml(c.symbol)}</span>
          <span class="${c.promote ? "pos" : "dim"}" style="margin-left:10px">${
            c.promote ? "PROMOTED" : "passed over"}</span>
          <span class="${c.direction === "long" ? "pos" : c.direction === "short" ? "neg" : "dim"}"
            style="margin-left:10px">${escapeHtml((c.direction || "neutral").toUpperCase())}</span>
          <span class="panel-note">confidence ${escapeHtml(c.confidence || "?")} · regime-artifact risk ${
            escapeHtml(c.calendar_artifact_risk || "?")}</span>
          ${c.promote ? `<button class="ghost panel-btn" data-arb-dive="${i}">Deep dive → draft thesis</button>` : ""}
        </div>
        ${c.claim_sketch ? `<p class="explain">${escapeHtml(c.claim_sketch)}</p>` : ""}
        <p class="explain dim">${escapeHtml(c.reason || "")}</p>
        ${(c.legs || []).map((leg) => `
          <div class="explain" style="margin:4px 0 0 12px">
            • ${escapeHtml(leg.claim)} ${srcTag(leg)}
            ${leg.rejected ? `<span class="neg"> — rejected: ${escapeHtml(leg.rejected)}</span>` : ""}
            ${leg.if_absent ? `<div class="dim" style="margin-left:14px">if nothing found: ${
              escapeHtml(leg.if_absent)}</div>` : ""}
            ${(leg.verify_with || []).map((v) => `
              <div class="mono dim" style="margin-left:14px">check: ${escapeHtml(v.path)}${
                v.unknown_command ? ` <span class="neg">(not a real command)</span>` : ""} — ${
                escapeHtml(v.expect || "")}</div>`).join("")}
          </div>`).join("")}
        <div class="msg" id="arb-dive-msg-${i}"></div>
      </div>`).join("");
  box.querySelectorAll("[data-arb-dive]").forEach((btn) => {
    btn.onclick = () => arbDeepDive(cands[+btn.dataset.arbDive], +btn.dataset.arbDive, btn);
  });
}

async function arbDeepDive(candidate, i, btn) {
  const msg = $(`arb-dive-msg-${i}`);
  btn.disabled = true;
  msg.textContent = "Trying to refute each leg with live data…";
  try {
    const d = await api("/api/theses/deepdive?create_draft=true", {
      method: "POST",
      body: {
        symbol: candidate.symbol,
        direction: candidate.direction || "neutral",
        idea_source: candidate.idea_source || (arbSource() && arbSource().name),
        legs: candidate.legs || [],
      },
    });
    if (d.draft_thesis_id) {
      msg.innerHTML = `<span class="pos">Draft arbitrage thesis created</span> — ${
        d.evidence_frozen || 0} evidence snapshot(s), ${d.checks_installed || 0} falsifier(s). ` +
        `<button class="linkbtn" data-open-thesis="${d.draft_thesis_id}">Review the draft →</button>`;
      msg.querySelector("[data-open-thesis]").onclick = () =>
        openInTerminal("thesis=" + d.draft_thesis_id);
      await arbLoadTheses();
    } else {
      msg.innerHTML = `<span class="dim">The model chose not to proceed:</span> ${
        escapeHtml((d.dossier && d.dossier.summary) || "no summary")}`;
    }
  } catch (e) {
    msg.textContent = e.message;
  }
  btn.disabled = false;
}

// ---------- theses list ----------
const ARB_STATUS = { open: "dim", supported: "pos", broken: "neg", expired: "dim", closed: "dim" };

async function arbLoadTheses() {
  const box = $("arb-list");
  try {
    const all = await api("/api/theses");
    const sourceNames = new Set((arbSources && arbSources.sources || []).map((s) => s.name));
    const rows = all.filter((t) => sourceNames.has(t.source));
    if (!rows.length) {
      box.innerHTML = `<div class="empty">No arbitrage theses yet — promote a spread above to create a draft.</div>`;
      return;
    }
    box.innerHTML = `<table><thead><tr>
        <th>Title</th><th>Leg</th><th>Direction</th><th>Status</th><th>Review by</th>
      </tr></thead><tbody>` + rows.map((t) => `
      <tr class="clickrow" data-id="${t.id}" style="cursor:pointer" title="Open in the terminal">
        <td>${t.reviewed_at ? "" : `<span class="chip warn">draft</span> `}${escapeHtml(t.title)}</td>
        <td class="mono">${escapeHtml(t.symbols || "")}</td>
        <td class="${t.direction === "long" ? "pos" : t.direction === "short" ? "neg" : "dim"}">${
          escapeHtml(t.direction || "neutral")}</td>
        <td class="${ARB_STATUS[t.status] || "dim"}">${escapeHtml(t.status)}</td>
        <td class="mono dim">${t.review_by ? escapeHtml(String(t.review_by).slice(0, 10)) : "—"}</td>
      </tr>`).join("") + `</tbody></table>`;
    box.querySelectorAll("tr.clickrow").forEach((tr) => {
      tr.onclick = () => openInTerminal("thesis=" + tr.dataset.id);
    });
  } catch (e) {
    box.innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
  }
}

// ---------- bindings ----------
$("arb-run").onclick = arbRunCandidates;
$("arb-triage-run").onclick = arbTriageRun;
$("arb-refresh").onclick = arbLoadTheses;

// ---------- sidebar ----------
// The TERMINAL group is plain links (/#view deep links the terminal honours
// on load); this block drives the ON THIS SHEET group — click scrolls to the
// panel, and a scroll spy moves the active mark as the user scrolls.
const arbMain = document.querySelector("main.content");
const arbSecBtns = [...document.querySelectorAll("[data-arb-sec]")];
const arbSetActiveSec = (id) =>
  arbSecBtns.forEach((b) => b.classList.toggle("active", b.dataset.arbSec === id));
let arbSpyHold = 0;
arbSecBtns.forEach((b) => {
  b.onclick = () => {
    // Hold the spy while the smooth scroll lands: a click on the last panel
    // may never bring it to the top line, and the spy would undo the choice.
    arbSpyHold = Date.now() + 1000;
    arbSetActiveSec(b.dataset.arbSec);
    $(b.dataset.arbSec).scrollIntoView({ behavior: "smooth", block: "start" });
  };
});
let arbSpyQueued = false;
arbMain.addEventListener("scroll", () => {
  if (arbSpyQueued || Date.now() < arbSpyHold) return;
  arbSpyQueued = true;
  requestAnimationFrame(() => {
    arbSpyQueued = false;
    // Active = the last panel whose top has passed a line just below the
    // top of the pane.
    const line = arbMain.getBoundingClientRect().top + 140;
    let current = arbSecBtns[0].dataset.arbSec;
    arbSecBtns.forEach((b) => {
      if ($(b.dataset.arbSec).getBoundingClientRect().top <= line) current = b.dataset.arbSec;
    });
    arbSetActiveSec(current);
  });
});

// ---------- boot ----------
// The sheet has no auth screen of its own: it rides the terminal's session.
(async function boot() {
  if (!token) {
    const msg = `<div class="empty">Not signed in. <a href="/">Open the terminal</a>, log in, then reload this sheet.</div>`;
    $("arb-cands").innerHTML = msg;
    $("arb-list").innerHTML = msg;
    $("arb-cand-note").textContent = "";
    $("arb-triage-note").textContent = "signed out";
    setStatus("SIGNED OUT");
    return;
  }
  try {
    const me = await api("/api/auth/me");
    $("who").textContent = `${me.username} · arbitrage`;
  } catch (e) {
    $("arb-cands").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
    return;
  }
  await arbLoadSources();
  arbLoadTheses();
  arbTriageStatus();
})();
