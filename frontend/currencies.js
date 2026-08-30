// MFT — currencies sheet.
// The FX basics over the /currency registry commands: a major-pair board
// (pairs), a converter and cross-rate matrix (snapshots via the ECB fixings),
// any pair's history (price/historical) and the ISO directory (search). The
// sheet shares the terminal's stylesheet and its localStorage session
// (mft_token) but carries none of the SPA's code. Opening it loads the board,
// the matrix and the default chart once; everything else waits for a press.
const API = "";
const token = localStorage.getItem("mft_token") || null;
const charts = {};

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
const PALETTE = ["#00c805", "#5ac8fa", "#ffd60a", "#ff5000", "#bf5af2", "#f5f6f7", "#ff8fab", "#64d2ff"];

// Same axis dress as the terminal's drawLine, minus its measure tool.
function drawLine(canvasId, labels, datasets) {
  if (charts[canvasId]) charts[canvasId].destroy();
  const axisTicks = { color: "#6f7377", font: { family: "'IBM Plex Mono', monospace", size: 10 } };
  charts[canvasId] = new Chart($(canvasId), {
    type: "line",
    data: {
      labels,
      datasets: datasets.map((ds) => ({
        label: ds.label, data: ds.data, borderColor: ds.color,
        borderWidth: 1.8, pointRadius: 0, spanGaps: true,
        fill: false, backgroundColor: ds.color + "14",
      })),
    },
    options: {
      animation: false,
      interaction: { mode: "index", intersect: false },
      plugins: { legend: { display: datasets.length > 1, labels: { color: "#f5f6f7", boxWidth: 14 } } },
      scales: {
        x: { ticks: { ...axisTicks, maxTicksLimit: 8 }, grid: { color: "#191b1c" } },
        y: { ticks: axisTicks, grid: { color: "#191b1c" } },
      },
    },
  });
}

// Rates cover four orders of magnitude (JPY vs GBP): show more digits the
// smaller the number so USDJPY and EURGBP are both readable.
const fxRate = (v) => v == null ? "-"
  : v >= 100 ? v.toFixed(2) : v >= 1 ? v.toFixed(4) : v.toFixed(5);

// Quotes carry day change as a fraction (0.0042 = +0.42%).
const fxPct = (frac) => frac == null ? "-"
  : (frac >= 0 ? "+" : "") + (frac * 100).toFixed(2) + "%";

const fxAmount = (v) => v.toLocaleString(undefined, {
  minimumFractionDigits: 2, maximumFractionDigits: v < 1 ? 5 : 2 });

// ---------- major pairs ----------
async function fxRunMajors() {
  $("fx-mj-note").textContent = "loading…";
  setStatus("CURRENCIES: MAJORS");
  try {
    const d = await api("/api/v1/currency/pairs");
    $("fx-mj-note").textContent = `${d.provider} · ${d.results.length} pairs`;
    $("fx-mj-warn").textContent = (d.warnings || []).join(" ");
    $("fx-mj-out").innerHTML = `<div class="tablewrap"><table>
      <tr><th style="text-align:left">Pair</th><th>Last</th><th>Day</th><th>Day range</th><th>52-wk range</th></tr>` +
      d.results.map((r) => `<tr data-fx-sym="${escapeHtml(r.symbol || "")}" style="cursor:pointer" title="Chart ${escapeHtml(r.pair || "")}">
        <td style="text-align:left" class="mono">${escapeHtml(r.pair || "")}</td>
        <td class="mono">${fxRate(r.rate)}</td>
        <td class="mono ${r.change_percent == null ? "dim" : cls(r.change_percent)}">${fxPct(r.change_percent)}</td>
        <td class="mono dim">${r.day_low != null && r.day_high != null ? `${fxRate(r.day_low)} – ${fxRate(r.day_high)}` : "-"}</td>
        <td class="mono dim">${r.year_low != null && r.year_high != null ? `${fxRate(r.year_low)} – ${fxRate(r.year_high)}` : "-"}</td>
      </tr>`).join("") + `</table></div>`;
    $("fx-mj-out").querySelectorAll("[data-fx-sym]").forEach((tr) => {
      tr.onclick = () => {
        $("fx-pair").value = tr.dataset.fxSym;
        fxRunHistory();
        $("fx-chart").scrollIntoView({ behavior: "smooth", block: "center" });
      };
    });
    setStatus("CURRENCIES: MAJORS READY");
  } catch (e) {
    $("fx-mj-note").textContent = "";
    $("fx-mj-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- converter ----------
async function fxRunConvert() {
  const amount = parseFloat($("fx-cv-amount").value.replace(/,/g, ""));
  const from = ($("fx-cv-from").value.trim() || "USD").toUpperCase();
  const to = ($("fx-cv-to").value.trim() || "EUR").toUpperCase();
  if (!isFinite(amount)) { $("fx-cv-amount").focus(); return; }
  $("fx-cv-note").textContent = "converting…";
  setStatus("CURRENCIES: CONVERT");
  try {
    let rate = 1, asOf = null;
    if (from !== to) {
      const qs = new URLSearchParams({ base: from, counter_currencies: to, provider: "frankfurter" });
      const d = await api(`/api/v1/currency/snapshots?${qs}`);
      const row = d.results.find((r) => r.currency === to);
      if (!row || row.rate == null) throw new Error(`No ${from}/${to} fixing — check both codes in the directory below`);
      rate = row.rate;
      asOf = row.date;
    }
    $("fx-cv-note").textContent = asOf ? `ECB daily fixing · as of ${asOf}` : "same currency";
    const out = $("fx-cv-out");
    out.style.display = "";
    out.innerHTML =
      `<div class="metric"><div class="k">${escapeHtml(fxAmount(amount))} ${escapeHtml(from)} =</div>
        <div class="v">${escapeHtml(fxAmount(amount * rate))} ${escapeHtml(to)}</div></div>` +
      `<div class="metric"><div class="k">Rate</div>
        <div class="v">1 ${escapeHtml(from)} = ${fxRate(rate)} ${escapeHtml(to)}</div></div>` +
      `<div class="metric"><div class="k">Inverse</div>
        <div class="v">1 ${escapeHtml(to)} = ${fxRate(1 / rate)} ${escapeHtml(from)}</div></div>`;
    setStatus("CURRENCIES: CONVERTED");
  } catch (e) {
    $("fx-cv-note").textContent = "";
    $("fx-cv-out").style.display = "";
    $("fx-cv-out").innerHTML = `<div class="errbox" style="grid-column:1/-1">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- pair history ----------
async function fxRunHistory() {
  const pair = ($("fx-pair").value.trim() || "EURUSD").toUpperCase().replace(/[\/\s]/g, "");
  const provider = $("fx-hist-provider").value;
  const months = Number($("fx-range").value);
  const start = new Date();
  start.setMonth(start.getMonth() - months);
  const startStr = start.toISOString().slice(0, 10);
  $("fx-hist-note").textContent = `loading ${pair}…`;
  $("fx-hist-warn").innerHTML = "";
  setStatus("CURRENCIES: " + pair);
  try {
    const qs = new URLSearchParams({ symbol: pair, provider, start_date: startStr });
    const d = await api(`/api/v1/currency/price/historical?${qs}`);
    // Yahoo rows carry OHLC (plot close); Frankfurter rows carry one column
    // per quote currency (plot the first non-date numeric column).
    const rows = d.results;
    let value;
    if (rows.length && rows[0].close != null) value = (r) => r.close;
    else {
      const col = Object.keys(rows[0] || {}).find((k) => k !== "date" && typeof rows[0][k] === "number");
      if (!col) throw new Error("No plottable series in the response");
      value = (r) => r[col];
    }
    const labels = rows.map((r) => String(r.date).slice(0, 10));
    const series = rows.map(value).filter((v) => v != null);
    drawLine("fx-chart", labels, [{ label: pair, data: rows.map(value), color: PALETTE[0] }]);
    const first = series[0], last = series[series.length - 1];
    const high = Math.max(...series), low = Math.min(...series);
    const chg = first && last != null ? (last / first) - 1 : null;
    $("fx-hist-note").textContent = `${d.provider} · ${rows.length} bars`;
    const stats = $("fx-hist-stats");
    stats.style.display = "";
    stats.innerHTML =
      `<div class="metric"><div class="k">Last</div><div class="v">${fxRate(last)}</div></div>` +
      `<div class="metric"><div class="k">${months}M high</div><div class="v">${fxRate(high)}</div></div>` +
      `<div class="metric"><div class="k">${months}M low</div><div class="v">${fxRate(low)}</div></div>` +
      `<div class="metric"><div class="k">${months}M change</div><div class="v ${chg == null ? "" : cls(chg)}">${fxPct(chg)}</div></div>`;
    $("fx-hist-warn").textContent = (d.warnings || []).join(" ");
    setStatus("CURRENCIES: CHART READY");
  } catch (e) {
    $("fx-hist-note").textContent = "";
    $("fx-hist-stats").style.display = "none";
    $("fx-hist-warn").innerHTML = `<div class="errbox">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- cross-rate matrix ----------
const MATRIX_CODES = ["USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "CNY"];

async function fxRunMatrix() {
  $("fx-mx-note").textContent = "loading…";
  setStatus("CURRENCIES: MATRIX");
  try {
    // One call: the euro fixings price every currency, and any cross falls
    // out by triangulation — rate(A→B) = rate(EUR→B) / rate(EUR→A).
    const d = await api("/api/v1/currency/snapshots?base=EUR&provider=frankfurter");
    const eur = { EUR: 1 };
    d.results.forEach((r) => { eur[r.currency] = r.rate; });
    const missing = MATRIX_CODES.filter((c) => eur[c] == null);
    if (missing.length) throw new Error("No fixing for " + missing.join(", "));
    const asOf = d.results.find((r) => r.date)?.date;
    $("fx-mx-note").textContent = `frankfurter${asOf ? " · as of " + asOf : ""}`;
    $("fx-mx-out").innerHTML = `<div class="tablewrap"><table>
      <tr><th style="text-align:left">1 unit of ↓</th>${MATRIX_CODES.map((c) => `<th>${c}</th>`).join("")}</tr>` +
      MATRIX_CODES.map((a) => `<tr>
        <td style="text-align:left" class="mono">${a}</td>` +
        MATRIX_CODES.map((b) => a === b
          ? `<td class="mono dim">1</td>`
          : `<td class="mono">${fxRate(eur[b] / eur[a])}</td>`).join("") +
      `</tr>`).join("") + `</table></div>`;
    setStatus("CURRENCIES: MATRIX READY");
  } catch (e) {
    $("fx-mx-note").textContent = "";
    $("fx-mx-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- cross rates (custom base) ----------
async function fxRunSnapshots() {
  const base = ($("fx-base").value.trim() || "USD").toUpperCase();
  const counters = $("fx-counters").value.trim().toUpperCase();
  const provider = $("fx-snap-provider").value;
  $("fx-snap-note").textContent = `loading ${base} crosses…`;
  $("fx-snap-warn").innerHTML = "";
  $("fx-snap-out").innerHTML = `<div class="empty">Loading cross rates for ${escapeHtml(base)}…</div>`;
  setStatus("CURRENCIES: " + base + " CROSSES");
  try {
    const qs = new URLSearchParams({ base, provider });
    if (counters) qs.set("counter_currencies", counters);
    const d = await api(`/api/v1/currency/snapshots?${qs}`);
    const hasChg = d.results.some((r) => r.change_percent != null);
    const asOf = d.results.find((r) => r.date)?.date;
    $("fx-snap-note").textContent =
      `${d.provider}${asOf ? " · as of " + asOf : ""} · ${d.results.length} crosses`;
    $("fx-snap-warn").textContent = (d.warnings || []).join(" ");
    $("fx-snap-out").innerHTML = `<div class="tablewrap"><table>
      <tr><th style="text-align:left">Pair</th><th>Rate</th><th>Inverse</th>${hasChg ? "<th>Day</th>" : ""}</tr>` +
      d.results.map((r) => `<tr>
        <td style="text-align:left" class="mono">${escapeHtml(base)}/${escapeHtml(r.currency || "")}</td>
        <td class="mono">${fxRate(r.rate)}</td>
        <td class="mono dim">${r.rate ? fxRate(1 / r.rate) : "-"}</td>
        ${hasChg ? `<td class="mono ${r.change_percent == null ? "dim" : cls(r.change_percent)}">${fxPct(r.change_percent)}</td>` : ""}
      </tr>`).join("") + `</table></div>`;
    setStatus("CURRENCIES: RATES READY");
  } catch (e) {
    $("fx-snap-note").textContent = "";
    $("fx-snap-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- directory ----------
async function fxRunDirectory() {
  const q = $("fx-dir-query").value.trim();
  $("fx-dir-note").textContent = "loading…";
  $("fx-dir-out").innerHTML = `<div class="empty">Loading the currency directory…</div>`;
  setStatus("CURRENCIES: DIRECTORY");
  try {
    const qs = new URLSearchParams({ provider: "frankfurter" });
    if (q) qs.set("query", q);
    const d = await api(`/api/v1/currency/search?${qs}`);
    $("fx-dir-note").textContent = `${d.results.length} currencies`;
    $("fx-dir-out").innerHTML = `<div class="tablewrap"><table>
      <tr><th>Code</th><th style="text-align:left">Name</th></tr>` +
      d.results.map((r) => `<tr>
        <td class="mono">${escapeHtml(r.code || "")}</td>
        <td style="text-align:left">${escapeHtml(r.name || "")}</td>
      </tr>`).join("") + `</table></div>`;
    setStatus("CURRENCIES: DIRECTORY READY");
  } catch (e) {
    $("fx-dir-note").textContent = "";
    $("fx-dir-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- bindings ----------
$("fx-cv-run").onclick = fxRunConvert;
$("fx-cv-swap").onclick = () => {
  const from = $("fx-cv-from").value;
  $("fx-cv-from").value = $("fx-cv-to").value;
  $("fx-cv-to").value = from;
  fxRunConvert();
};
["fx-cv-amount", "fx-cv-from", "fx-cv-to"].forEach((id) => {
  $(id).onkeydown = (ev) => { if (ev.key === "Enter") fxRunConvert(); };
});
$("fx-hist-run").onclick = fxRunHistory;
$("fx-pair").onkeydown = (ev) => { if (ev.key === "Enter") fxRunHistory(); };
$("fx-pair-quick").querySelectorAll("[data-fx-pair]").forEach((c) => {
  c.onclick = () => { $("fx-pair").value = c.dataset.fxPair; fxRunHistory(); };
});
$("fx-snap-run").onclick = fxRunSnapshots;
$("fx-base").onkeydown = (ev) => { if (ev.key === "Enter") fxRunSnapshots(); };
$("fx-counters").onkeydown = (ev) => { if (ev.key === "Enter") fxRunSnapshots(); };
$("fx-base-quick").querySelectorAll("[data-fx-base]").forEach((c) => {
  c.onclick = () => { $("fx-base").value = c.dataset.fxBase; fxRunSnapshots(); };
});
$("fx-dir-run").onclick = fxRunDirectory;
$("fx-dir-query").onkeydown = (ev) => { if (ev.key === "Enter") fxRunDirectory(); };

// ---------- sidebar ----------
// The TERMINAL group is plain links (/#view deep links the terminal honours
// on load); this block drives the ON THIS SHEET group — click scrolls to the
// panel, and a scroll spy moves the active mark as the user scrolls.
const fxMain = document.querySelector("main.content");
const fxSecBtns = [...document.querySelectorAll("[data-fx-sec]")];
const fxSetActiveSec = (id) =>
  fxSecBtns.forEach((b) => b.classList.toggle("active", b.dataset.fxSec === id));
let fxSpyHold = 0;
fxSecBtns.forEach((b) => {
  b.onclick = () => {
    // Hold the spy while the smooth scroll lands: a click on the last panel
    // may never bring it to the top line, and the spy would undo the choice.
    fxSpyHold = Date.now() + 1000;
    fxSetActiveSec(b.dataset.fxSec);
    $(b.dataset.fxSec).scrollIntoView({ behavior: "smooth", block: "start" });
  };
});
let fxSpyQueued = false;
fxMain.addEventListener("scroll", () => {
  if (fxSpyQueued || Date.now() < fxSpyHold) return;
  fxSpyQueued = true;
  requestAnimationFrame(() => {
    fxSpyQueued = false;
    // Active = the last panel whose top has passed a line just below the
    // top of the pane.
    const line = fxMain.getBoundingClientRect().top + 140;
    let current = fxSecBtns[0].dataset.fxSec;
    fxSecBtns.forEach((b) => {
      if ($(b.dataset.fxSec).getBoundingClientRect().top <= line) current = b.dataset.fxSec;
    });
    fxSetActiveSec(current);
  });
});

// ---------- boot ----------
// The sheet has no auth screen of its own: it rides the terminal's session.
(async function boot() {
  if (!token) {
    const msg = `<div class="empty">Not signed in. <a href="/">Open the terminal</a>, log in, then reload this sheet.</div>`;
    $("fx-mj-out").innerHTML = msg;
    $("fx-mx-out").innerHTML = msg;
    $("fx-snap-out").innerHTML = msg;
    $("fx-dir-out").innerHTML = msg;
    setStatus("SIGNED OUT");
    return;
  }
  try {
    const me = await api("/api/auth/me");
    $("who").textContent = `${me.username} · currencies`;
  } catch (e) {
    $("fx-mj-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
    return;
  }
  fxRunMajors();
  fxRunMatrix();
  fxRunHistory();
})();
