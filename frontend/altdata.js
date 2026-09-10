// MFT — alt-data sheet.
// The free alternative-data reads over the /altdata registry commands. The
// attention half: what the crowd is reading (wiki/views + wiki/search),
// searching for (trends/interest) and who is hiring (jobs/board). The
// physical half: planes (travel/tsa), trains (rail/weekly), boxes
// (ports/la_teu), layoffs (warn/notices), power (grid/*) and weather/crops.
// The sheet shares the terminal's stylesheet and its localStorage session
// (mft_token) but carries none of the SPA's code. Opening it loads the
// slow-moving boards once; the fast-moving ones (grids, weather, crops) and
// Google Trends wait for a press — Trends because the endpoint is unofficial
// and rate-limits hard.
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

const num = (v) => v == null ? "-" : Math.round(v).toLocaleString();
const pct = (frac) => frac == null ? "-"
  : (frac >= 0 ? "+" : "") + (frac * 100).toFixed(1) + "%";
const mean = (xs) => xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null;

// Long-form rows ({date, <key>, <value>}) -> aligned per-series arrays over
// the union of dates, ready for drawLine.
function pivotSeries(rows, key, value) {
  const dates = [...new Set(rows.map((r) => String(r.date).slice(0, 10)))].sort();
  const names = [...new Set(rows.map((r) => r[key]))];
  const grid = {};
  names.forEach((n) => { grid[n] = {}; });
  rows.forEach((r) => { grid[r[key]][String(r.date).slice(0, 10)] = r[value]; });
  return {
    labels: dates,
    series: names.map((n, i) => ({
      label: n,
      color: PALETTE[i % PALETTE.length],
      data: dates.map((d) => grid[n][d] ?? null),
    })),
  };
}

// ---------- consumer card spend (Facteus brand panel) ----------
async function adRunSpend() {
  $("ad-cs-note").textContent = "loading…";
  setStatus("ALT DATA: CARD SPEND");
  try {
    const brand = $("ad-cs-brand").value.trim() || "CMG";
    const d = await api(`/api/v1/altdata/spend/brand?${new URLSearchParams({ brand })}`);
    const x = d.extra || {};
    const rows = d.results;
    drawLine("ad-cs-chart", rows.map((r) => String(r.month).slice(0, 7)), [
      { label: "sales YoY %", color: PALETTE[0], data: rows.map((r) => r.sales_yoy_pct) },
      { label: "transactions YoY %", color: PALETTE[1], data: rows.map((r) => r.txn_yoy_pct) },
    ]);
    $("ad-cs-note").textContent =
      `${d.provider} · ${x.brand || ""}${x.ticker ? ` (${x.ticker})` : ""} · panel updated ${x.updated || "?"}`;
    const stats = $("ad-cs-stats");
    stats.style.display = "";
    stats.innerHTML =
      `<div class="metric"><div class="k">Panel sales ${(x.latest_month || "").slice(0, 7)}</div><div class="v">$${num(x.latest_sales_usd)}</div></div>` +
      `<div class="metric"><div class="k">Sales YoY</div><div class="v ${x.latest_sales_yoy_pct == null ? "" : cls(x.latest_sales_yoy_pct)}">${pctNum(x.latest_sales_yoy_pct)}</div></div>` +
      `<div class="metric"><div class="k">Transactions YoY</div><div class="v ${x.latest_txn_yoy_pct == null ? "" : cls(x.latest_txn_yoy_pct)}">${pctNum(x.latest_txn_yoy_pct)}</div></div>`;
    $("ad-cs-out").innerHTML = `<table>
      <tr><th style="text-align:left">Month</th><th>Panel sales</th><th>Sales YoY</th><th>Txns YoY</th></tr>` +
      rows.slice(-12).reverse().map((r) => `<tr>
        <td style="text-align:left">${String(r.month).slice(0, 7)}</td>
        <td class="mono">$${num(r.sales_usd)}</td>
        <td class="mono ${r.sales_yoy_pct == null ? "dim" : cls(r.sales_yoy_pct)}">${pctNum(r.sales_yoy_pct)}</td>
        <td class="mono ${r.txn_yoy_pct == null ? "dim" : cls(r.txn_yoy_pct)}">${pctNum(r.txn_yoy_pct)}</td>
      </tr>`).join("") + `</table>`;
    $("ad-cs-warn").textContent = (d.warnings || [])[0] || "";
    adRunSpendShare(brand);
    setStatus("ALT DATA: CARD SPEND READY");
  } catch (e) {
    $("ad-cs-note").textContent = "";
    $("ad-cs-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

async function adRunSpendShare(brand) {
  try {
    const d = await api(`/api/v1/altdata/spend/share?${new URLSearchParams({ brand })}`);
    const rows = d.results;
    const quarters = [...new Set(rows.map((r) => r.quarter))];
    const names = [...new Set(rows.map((r) => r.brand))];
    const grid = {};
    rows.forEach((r) => { grid[`${r.brand}|${r.quarter}`] = r.share_pct; });
    $("ad-cs-share").innerHTML = `<table>
      <tr><th style="text-align:left">Category share</th>${quarters.map((q) => `<th>${escapeHtml(q)}</th>`).join("")}</tr>` +
      names.map((n) => `<tr>
        <td style="text-align:left">${escapeHtml(n)}</td>` +
        quarters.map((q) => {
          const v = grid[`${n}|${q}`];
          return `<td class="mono">${v == null ? "-" : v.toFixed(1) + "%"}</td>`;
        }).join("") + `</tr>`).join("") + `</table>`;
  } catch (e) {
    $("ad-cs-share").innerHTML = "";  // share is a bonus view — the monthly read stands alone
  }
}

async function adRunSpendCompare() {
  $("ad-cs-note").textContent = "loading…";
  setStatus("ALT DATA: SPEND COMPARE");
  try {
    const brands = $("ad-cs-peers").value;
    const d = await api(`/api/v1/altdata/spend/compare?${new URLSearchParams({ brands })}`);
    const { labels, series } = pivotSeries(
      d.results.map((r) => ({ date: r.month, brand: r.brand, yoy_pct: r.yoy_pct })),
      "brand", "yoy_pct");
    drawLine("ad-cs-chart", labels.map((l) => l.slice(0, 7)), series);
    $("ad-cs-note").textContent = `${d.provider} · sales YoY % · ${series.length} brands`;
    $("ad-cs-warn").textContent = (d.warnings || [])[0] || "";
    setStatus("ALT DATA: SPEND COMPARE READY");
  } catch (e) {
    $("ad-cs-note").textContent = "";
    $("ad-cs-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- wikipedia attention ----------
function adPages() {
  return $("ad-wk-pages").value.split("|").map((p) => p.trim()).filter(Boolean);
}

async function adRunWiki() {
  const pages = adPages();
  if (!pages.length) { $("ad-wk-pages").focus(); return; }
  const days = Number($("ad-wk-range").value);
  const start = new Date();
  start.setDate(start.getDate() - days);
  $("ad-wk-note").textContent = "loading…";
  $("ad-wk-warn").textContent = "";
  setStatus("ALT DATA: WIKI");
  try {
    const qs = new URLSearchParams({ pages: pages.join(" | "), start_date: start.toISOString().slice(0, 10) });
    const d = await api(`/api/v1/altdata/wiki/views?${qs}`);
    const { labels, series } = pivotSeries(d.results, "page", "views");
    drawLine("ad-wk-chart", labels, series);
    $("ad-wk-note").textContent = `${d.provider} · ${series.length} pages · ${labels.length} days`;
    $("ad-wk-warn").textContent = (d.warnings || []).join(" ");
    // Momentum: the last 7 days of attention against the 30 days before them.
    $("ad-wk-out").innerHTML = `<div class="tablewrap"><table>
      <tr><th style="text-align:left">Article</th><th>Last day</th><th>7d avg</th><th>30d avg</th><th>7d vs prior 30d</th></tr>` +
      series.map((s) => {
        const vals = s.data.filter((v) => v != null);
        const last7 = mean(vals.slice(-7));
        const prior30 = mean(vals.slice(-37, -7));
        const chg = last7 != null && prior30 ? last7 / prior30 - 1 : null;
        return `<tr>
          <td style="text-align:left">${escapeHtml(s.label)}</td>
          <td class="mono">${num(vals[vals.length - 1])}</td>
          <td class="mono">${num(last7)}</td>
          <td class="mono dim">${num(prior30)}</td>
          <td class="mono ${chg == null ? "dim" : cls(chg)}">${pct(chg)}</td>
        </tr>`;
      }).join("") + `</table></div>`;
    setStatus("ALT DATA: WIKI READY");
  } catch (e) {
    $("ad-wk-note").textContent = "";
    $("ad-wk-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

function adAddPage(title) {
  const pages = adPages();
  if (!pages.includes(title)) pages.push(title);
  $("ad-wk-pages").value = pages.join(" | ");
  adRunWiki();
  $("ad-wk-chart").scrollIntoView({ behavior: "smooth", block: "center" });
}

// ---------- title lookup ----------
async function adRunLookup() {
  const q = $("ad-lk-query").value.trim();
  if (!q) { $("ad-lk-query").focus(); return; }
  $("ad-lk-note").textContent = "searching…";
  setStatus("ALT DATA: LOOKUP");
  try {
    const d = await api(`/api/v1/altdata/wiki/search?${new URLSearchParams({ query: q })}`);
    $("ad-lk-note").textContent = `${d.results.length} matches`;
    $("ad-lk-out").innerHTML = `<div class="tablewrap"><table>
      <tr><th style="text-align:left">Canonical title — click to add</th><th style="text-align:left">Article</th></tr>` +
      d.results.map((r) => `<tr data-ad-title="${escapeHtml(r.title || "")}" style="cursor:pointer" title="Add to the attention chart">
        <td style="text-align:left" class="mono">${escapeHtml(r.title || "")}</td>
        <td style="text-align:left" class="dim">${r.url ? `<a href="${escapeHtml(r.url)}" target="_blank" rel="noopener">${escapeHtml(String(r.url).replace(/^https?:\/\//, ""))}</a>` : "-"}</td>
      </tr>`).join("") + `</table></div>`;
    $("ad-lk-out").querySelectorAll("[data-ad-title]").forEach((tr) => {
      tr.onclick = (ev) => { if (ev.target.tagName !== "A") adAddPage(tr.dataset.adTitle); };
    });
    setStatus("ALT DATA: LOOKUP READY");
  } catch (e) {
    $("ad-lk-note").textContent = "";
    $("ad-lk-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- google trends ----------
async function adRunTrends() {
  const terms = $("ad-tr-terms").value.trim();
  if (!terms) { $("ad-tr-terms").focus(); return; }
  const geo = $("ad-tr-geo").value.trim().toUpperCase();
  $("ad-tr-note").textContent = "asking Google… (slow, unofficial)";
  $("ad-tr-warn").textContent = "";
  setStatus("ALT DATA: TRENDS");
  try {
    const qs = new URLSearchParams({ terms, timeframe: $("ad-tr-range").value });
    if (geo) qs.set("geo", geo);
    const d = await api(`/api/v1/altdata/trends/interest?${qs}`);
    const { labels, series } = pivotSeries(d.results, "term", "interest");
    drawLine("ad-tr-chart", labels, series);
    $("ad-tr-note").textContent = `${d.provider} · ${(d.extra || {}).geo || "worldwide"} · ${labels.length} points`;
    $("ad-tr-warn").textContent = (d.warnings || []).join(" ");
    $("ad-tr-out").innerHTML = `<div class="tablewrap"><table>
      <tr><th style="text-align:left">Term</th><th>Latest</th><th>Average</th><th>Peak (=100) on</th></tr>` +
      series.map((s) => {
        const vals = s.data.filter((v) => v != null);
        const peakAt = labels[s.data.indexOf(Math.max(...vals))];
        return `<tr>
          <td style="text-align:left">${escapeHtml(s.label)}</td>
          <td class="mono">${num(vals[vals.length - 1])}</td>
          <td class="mono dim">${num(mean(vals))}</td>
          <td class="mono dim">${escapeHtml(peakAt || "-")}</td>
        </tr>`;
      }).join("") + `</table></div>`;
    setStatus("ALT DATA: TRENDS READY");
  } catch (e) {
    $("ad-tr-note").textContent = "";
    $("ad-tr-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- job boards ----------
async function adRunJobs() {
  const board = $("ad-jb-board").value.trim().toLowerCase();
  if (!board) { $("ad-jb-board").focus(); return; }
  const provider = $("ad-jb-provider").value;
  $("ad-jb-note").textContent = `loading ${board}…`;
  setStatus("ALT DATA: JOBS");
  try {
    const d = await api(`/api/v1/altdata/jobs/board?${new URLSearchParams({ board, provider })}`);
    const x = d.extra || {};
    $("ad-jb-note").textContent = `${d.provider} · ${board}`;
    const stats = $("ad-jb-stats");
    stats.style.display = "";
    stats.innerHTML =
      `<div class="metric"><div class="k">Open roles</div><div class="v">${num(x.total)}</div></div>` +
      `<div class="metric"><div class="k">Departments</div><div class="v">${num(x.departments)}</div></div>` +
      `<div class="metric"><div class="k">Newest posting</div><div class="v">${escapeHtml(x.newest || "-")}</div></div>`;
    const depts = Object.entries(x.by_department || {}).sort((a, b) => b[1] - a[1]);
    $("ad-jb-depts").innerHTML = depts.length < 2 ? "" : `<table>
      <tr><th style="text-align:left">Department</th><th>Open roles</th><th style="text-align:left"></th></tr>` +
      depts.slice(0, 12).map(([name, n]) => `<tr>
        <td style="text-align:left">${escapeHtml(name)}</td>
        <td class="mono">${num(n)}</td>
        <td style="text-align:left" class="dim mono">${"▪".repeat(Math.max(1, Math.round(n / depts[0][1] * 30)))}</td>
      </tr>`).join("") + `</table>`;
    $("ad-jb-out").innerHTML = `<table>
      <tr><th style="text-align:left">Newest postings</th><th style="text-align:left">Department</th><th style="text-align:left">Location</th><th>Posted</th></tr>` +
      d.results.slice(0, 25).map((r) => `<tr>
        <td style="text-align:left">${r.url ? `<a href="${escapeHtml(r.url)}" target="_blank" rel="noopener">${escapeHtml(r.title || "")}</a>` : escapeHtml(r.title || "")}</td>
        <td style="text-align:left" class="dim">${escapeHtml(r.department || "-")}</td>
        <td style="text-align:left" class="dim">${escapeHtml(r.location || "-")}</td>
        <td class="mono dim">${escapeHtml(r.posted || "-")}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: JOBS READY");
  } catch (e) {
    $("ad-jb-note").textContent = "";
    $("ad-jb-stats").style.display = "none";
    $("ad-jb-depts").innerHTML = "";
    $("ad-jb-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// Percent values that arrive as percent numbers (4.1 = +4.1%), unlike pct()'s fractions.
const pctNum = (v) => v == null ? "-" : (v >= 0 ? "+" : "") + Number(v).toFixed(1) + "%";
const signedNum = (v) => v == null ? "-" : (v >= 0 ? "+" : "") + Math.round(v).toLocaleString();

const shiftDate = (dt, days) => {
  const t = new Date(dt + "T12:00:00Z");
  t.setUTCDate(t.getUTCDate() - days);
  return t.toISOString().slice(0, 10);
};
const roll7 = (vals) => vals.map((v, i) => {
  const w = vals.slice(Math.max(0, i - 6), i + 1).filter((x) => x != null);
  return w.length ? w.reduce((a, b) => a + b, 0) / w.length : null;
});

// ---------- tsa throughput ----------
async function adRunTsa() {
  $("ad-ts-note").textContent = "loading…";
  setStatus("ALT DATA: TSA");
  try {
    const d = await api("/api/v1/altdata/travel/tsa");
    const x = d.extra || {};
    const byDate = {};
    d.results.forEach((r) => { byDate[String(r.date).slice(0, 10)] = r.travelers; });
    const thisYear = String(new Date().getFullYear());
    const cur = Object.keys(byDate).filter((dt) => dt.startsWith(thisYear)).sort();
    drawLine("ad-ts-chart", cur, [
      { label: thisYear + " (7d avg)", color: PALETTE[0], data: roll7(cur.map((dt) => byDate[dt])) },
      { label: "year ago (7d avg)", color: PALETTE[1], data: roll7(cur.map((dt) => byDate[shiftDate(dt, 364)] ?? null)) },
    ]);
    $("ad-ts-note").textContent = `${d.provider} · latest ${x.latest_day || ""}`;
    const stats = $("ad-ts-stats");
    stats.style.display = "";
    stats.innerHTML =
      `<div class="metric"><div class="k">Latest day</div><div class="v">${num(x.latest_travelers)}</div></div>` +
      `<div class="metric"><div class="k">7-day avg</div><div class="v">${num(x.avg7)}</div></div>` +
      `<div class="metric"><div class="k">7d avg vs year ago</div><div class="v ${x.avg7_yoy_pct == null ? "" : cls(x.avg7_yoy_pct)}">${pctNum(x.avg7_yoy_pct)}</div></div>`;
    $("ad-ts-out").innerHTML = "";
    setStatus("ALT DATA: TSA READY");
  } catch (e) {
    $("ad-ts-note").textContent = "";
    $("ad-ts-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- rail freight ----------
async function adRunRail() {
  $("ad-rl-note").textContent = "loading…";
  setStatus("ALT DATA: RAIL");
  try {
    const d = await api("/api/v1/altdata/rail/weekly");
    const rows = d.results;
    const labels = rows.map((r) => String(r.week_ending).slice(0, 10));
    drawLine("ad-rl-chart", labels, [
      { label: "carloads", color: PALETTE[0], data: rows.map((r) => r.carloads) },
      { label: "intermodal", color: PALETTE[1], data: rows.map((r) => r.intermodal) },
    ]);
    const last = rows[rows.length - 1];
    $("ad-rl-note").textContent = `${d.provider} · week ending ${(d.extra || {}).week_ending || ""}`;
    const stats = $("ad-rl-stats");
    stats.style.display = "";
    const tile = (k, units, yoy) =>
      `<div class="metric"><div class="k">${k}</div><div class="v">${num(units)} <span class="${yoy == null ? "dim" : cls(yoy)}" style="font-size:.7em">${pctNum(yoy)}</span></div></div>`;
    stats.innerHTML =
      tile("Total units", last.total_units, last.total_yoy_pct) +
      tile("Carloads", last.carloads, last.carloads_yoy_pct) +
      tile("Intermodal", last.intermodal, last.intermodal_yoy_pct);
    const movers = (d.extra || {}).movers || [];
    $("ad-rl-out").innerHTML = !movers.length ? "" : `<table>
      <tr><th style="text-align:left">Commodity movers, latest week</th><th>vs same week last year</th><th>Carloads</th></tr>` +
      movers.map((m) => `<tr>
        <td style="text-align:left">${escapeHtml(m.group || "")}</td>
        <td class="mono ${m.yoy_carloads == null ? "dim" : cls(m.yoy_carloads)}">${signedNum(m.yoy_carloads)}</td>
        <td class="mono dim">${num(m.carloads)}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: RAIL READY");
  } catch (e) {
    $("ad-rl-note").textContent = "";
    $("ad-rl-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- port of la ----------
const AD_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

async function adRunPorts() {
  $("ad-pt-note").textContent = "loading…";
  setStatus("ALT DATA: PORTS");
  try {
    const d = await api("/api/v1/altdata/ports/la_teu");
    const years = [...new Set(d.results.map((r) => r.year))].sort();
    drawLine("ad-pt-chart", AD_MONTHS, years.map((y, i) => ({
      label: String(y), color: PALETTE[i % PALETTE.length],
      data: AD_MONTHS.map((_, m) => (d.results.find((r) => r.year === y && r.month_num === m + 1) || {}).total_teus ?? null),
    })));
    const latest = d.results.filter((r) => r.year === years[years.length - 1]);
    $("ad-pt-note").textContent = `${d.provider} · through ${latest.length ? latest[latest.length - 1].month + " " + years[years.length - 1] : "-"}`;
    $("ad-pt-out").innerHTML = `<table>
      <tr><th style="text-align:left">Month</th><th>Total TEUs</th><th>Loaded imports</th><th>Loaded exports</th><th>YoY</th></tr>` +
      latest.map((r) => `<tr>
        <td style="text-align:left">${escapeHtml(r.month)} ${r.year}</td>
        <td class="mono">${num(r.total_teus)}</td>
        <td class="mono dim">${num(r.loaded_imports)}</td>
        <td class="mono dim">${num(r.loaded_exports)}</td>
        <td class="mono ${r.yoy_pct == null ? "dim" : cls(r.yoy_pct)}">${pctNum(r.yoy_pct)}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: PORTS READY");
  } catch (e) {
    $("ad-pt-note").textContent = "";
    $("ad-pt-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- warn layoffs ----------
async function adRunWarn() {
  $("ad-wn-note").textContent = "loading…";
  setStatus("ALT DATA: WARN");
  try {
    const d = await api("/api/v1/altdata/warn/notices?limit=40");
    const x = d.extra || {};
    $("ad-wn-note").textContent = `${d.provider} · ${x.total_in_file || 0} notices this fiscal year`;
    const stats = $("ad-wn-stats");
    stats.style.display = "";
    stats.innerHTML =
      `<div class="metric"><div class="k">Notices, 30d</div><div class="v">${num(x.notices_30d)}</div></div>` +
      `<div class="metric"><div class="k">Workers, 30d</div><div class="v">${num(x.workers_30d)}</div></div>` +
      `<div class="metric"><div class="k">Workers, 90d</div><div class="v">${num(x.workers_90d)}</div></div>`;
    $("ad-wn-out").innerHTML = `<table>
      <tr><th>Notice</th><th style="text-align:left">Company</th><th style="text-align:left">County</th><th style="text-align:left">Type</th><th>Workers</th></tr>` +
      d.results.map((r) => `<tr>
        <td class="mono dim">${escapeHtml(r.notice_date || "-")}</td>
        <td style="text-align:left">${escapeHtml(r.company || "")}</td>
        <td style="text-align:left" class="dim">${escapeHtml((r.county || "").replace(" County", ""))}</td>
        <td style="text-align:left" class="dim">${escapeHtml(r.type || "-")}</td>
        <td class="mono">${num(r.employees)}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: WARN READY");
  } catch (e) {
    $("ad-wn-note").textContent = "";
    $("ad-wn-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- power grids ----------
async function adRunGrid() {
  const choice = $("ad-gr-provider").value;
  const [provider, zone] = choice.split(":");
  $("ad-gr-note").textContent = `loading ${choice}…`;
  setStatus("ALT DATA: GRID");
  // ENTSO-E serves load only — no comparable fuel-mix endpoint here.
  if (provider === "entsoe") {
    try {
      const load = await api(`/api/v1/altdata/grid/load?${new URLSearchParams({ provider, zone })}`);
      drawLine("ad-gr-chart", load.results.map((r) => String(r.time).slice(5)),
        [{ label: `${zone} load (MW)`, color: PALETTE[0], data: load.results.map((r) => r.demand) }]);
      $("ad-gr-note").textContent = `entsoe · ${zone} · hourly actual load`;
      $("ad-gr-out").innerHTML = `<div class="empty">Fuel mix is served for the US operators only.</div>`;
      setStatus("ALT DATA: GRID READY");
    } catch (e) {
      $("ad-gr-note").textContent = "";
      $("ad-gr-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
      setStatus("ERR: " + e.message);
    }
    return;
  }
  try {
    const [load, mix] = await Promise.all([
      api(`/api/v1/altdata/grid/load?provider=${provider}`),
      api(`/api/v1/altdata/grid/fuel_mix?provider=${provider}`),
    ]);
    const labels = load.results.map((r) => String(r.time).slice(-5));
    const series = [{ label: "demand (MW)", color: PALETTE[0], data: load.results.map((r) => r.demand) }];
    if (load.results.some((r) => r.forecast)) {
      series.push({ label: "forecast", color: PALETTE[2], data: load.results.map((r) => r.forecast) });
    }
    if (load.results.some((r) => r.capacity)) {
      series.push({ label: "capacity", color: PALETTE[3], data: load.results.map((r) => r.capacity) });
    }
    drawLine("ad-gr-chart", labels, series);
    const mx = mix.extra || {};
    $("ad-gr-note").textContent = `${provider} · ${num(mx.total_mw)} MW · as of ${mx.as_of || "-"}`;
    const top = mix.results[0] || {};
    $("ad-gr-out").innerHTML = `<table>
      <tr><th style="text-align:left">Fuel</th><th>MW</th><th>Share</th><th style="text-align:left"></th></tr>` +
      mix.results.map((r) => `<tr>
        <td style="text-align:left">${escapeHtml(r.fuel || "")}</td>
        <td class="mono">${num(r.mw)}</td>
        <td class="mono dim">${r.share_pct == null ? "-" : r.share_pct + "%"}</td>
        <td style="text-align:left" class="dim mono">${r.mw > 0 && top.mw > 0 ? "▪".repeat(Math.max(1, Math.round(r.mw / top.mw * 30))) : ""}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: GRID READY");
  } catch (e) {
    $("ad-gr-note").textContent = "";
    $("ad-gr-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- weather & crops ----------
async function adRunWx() {
  const area = $("ad-wx-area").value.trim().toUpperCase() || "TX";
  $("ad-wx-note").textContent = `loading ${area} alerts…`;
  setStatus("ALT DATA: WEATHER");
  try {
    const d = await api(`/api/v1/altdata/weather/alerts?${new URLSearchParams({ area })}`);
    $("ad-wx-note").textContent = `${d.provider} · ${area} · ${(d.extra || {}).active || 0} active`;
    if (!d.results.length) {
      $("ad-wx-out").innerHTML = `<div class="empty">No active NWS alerts for ${escapeHtml(area)} — the good outcome.</div>`;
    } else {
      $("ad-wx-out").innerHTML = `<table>
        <tr><th style="text-align:left">Event</th><th style="text-align:left">Severity</th><th style="text-align:left">Where</th><th>Expires</th></tr>` +
        d.results.map((r) => `<tr>
          <td style="text-align:left">${escapeHtml(r.event || "")}</td>
          <td style="text-align:left" class="${["Severe", "Extreme"].includes(r.severity) ? "neg" : "dim"}">${escapeHtml(r.severity || "-")}</td>
          <td style="text-align:left" class="dim">${escapeHtml(r.areas || "")}</td>
          <td class="mono dim">${escapeHtml(String(r.expires || "").slice(5, 16))}</td>
        </tr>`).join("") + `</table>`;
    }
    setStatus("ALT DATA: WEATHER READY");
  } catch (e) {
    $("ad-wx-note").textContent = "";
    $("ad-wx-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

async function adRunCrops() {
  const commodity = $("ad-cr-commodity").value;
  $("ad-wx-note").textContent = `loading ${commodity.toLowerCase()} condition…`;
  $("ad-cr-warn").innerHTML = "";
  setStatus("ALT DATA: CROPS");
  try {
    const d = await api(`/api/v1/altdata/crops/progress?${new URLSearchParams({ commodity })}`);
    const { labels, series } = pivotSeries(d.results, "measure", "value");
    const grab = (name) => (series.find((s) => s.label === name) || {}).data || labels.map(() => null);
    const sum2 = (a, b) => labels.map((_, i) => (a[i] == null && b[i] == null) ? null : (a[i] || 0) + (b[i] || 0));
    drawLine("ad-cr-chart", labels, [
      { label: "% good + excellent", color: PALETTE[0], data: sum2(grab("% Good"), grab("% Excellent")) },
      { label: "% poor + very poor", color: PALETTE[3], data: sum2(grab("% Poor"), grab("% Very Poor")) },
    ]);
    $("ad-wx-note").textContent = `${d.provider} · ${commodity.toLowerCase()} · ${labels.length} weeks`;
    setStatus("ALT DATA: CROPS READY");
  } catch (e) {
    $("ad-wx-note").textContent = "";
    $("ad-cr-warn").innerHTML = `<div class="errbox">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- gdelt geopolitics ----------
async function adRunGdelt() {
  const query = $("ad-gd-query").value.trim();
  if (!query) { $("ad-gd-query").focus(); return; }
  const timespan = $("ad-gd-range").value;
  $("ad-gd-note").textContent = "asking GDELT… (~10s, rate-limited)";
  setStatus("ALT DATA: GDELT");
  try {
    const d = await api(`/api/v1/altdata/geo/gdelt?${new URLSearchParams({ query, timespan })}`);
    const hourly = ["24h", "1w"].includes(timespan);
    const labels = d.results.map((r) => hourly ? String(r.date).slice(5, 13) : String(r.date).slice(0, 10));
    drawLine("ad-gd-chart-vol", labels,
      [{ label: "share of global coverage (%)", color: PALETTE[0], data: d.results.map((r) => r.volume_pct) }]);
    drawLine("ad-gd-chart-tone", labels,
      [{ label: "average tone", color: PALETTE[3], data: d.results.map((r) => r.tone) }]);
    $("ad-gd-note").textContent = `${d.provider} · "${query}" · ${labels.length} points`;
    $("ad-gd-out").innerHTML = "";
    setStatus("ALT DATA: GDELT READY");
  } catch (e) {
    $("ad-gd-note").textContent = "";
    $("ad-gd-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- hacker news ----------
async function adRunHn() {
  const query = $("ad-hn-query").value.trim();
  if (!query) { $("ad-hn-query").focus(); return; }
  $("ad-hn-note").textContent = "searching…";
  $("ad-hn-warn").textContent = "";
  setStatus("ALT DATA: HN");
  try {
    const d = await api(`/api/v1/altdata/hn/mentions?${new URLSearchParams({ query, days: $("ad-hn-range").value })}`);
    drawLine("ad-hn-chart", d.results.map((r) => r.week),
      [{ label: "stories/week", color: PALETTE[1], data: d.results.map((r) => r.stories) }]);
    const x = d.extra || {};
    $("ad-hn-note").textContent = `${d.provider} · "${query}" · ${num(x.total_hits)} stories`;
    $("ad-hn-warn").textContent = (d.warnings || []).join(" ");
    $("ad-hn-out").innerHTML = `<table>
      <tr><th style="text-align:left">Top stories</th><th>Points</th><th>Comments</th><th>Date</th></tr>` +
      (x.top || []).map((r) => `<tr>
        <td style="text-align:left">${r.url ? `<a href="${escapeHtml(r.url)}" target="_blank" rel="noopener">${escapeHtml(r.title || "")}</a>` : escapeHtml(r.title || "")}</td>
        <td class="mono">${num(r.points)}</td>
        <td class="mono dim">${num(r.comments)}</td>
        <td class="mono dim">${escapeHtml(r.date || "-")}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: HN READY");
  } catch (e) {
    $("ad-hn-note").textContent = "";
    $("ad-hn-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- steam ----------
async function adRunSteam() {
  $("ad-sm-note").textContent = "loading…";
  setStatus("ALT DATA: STEAM");
  try {
    const d = await api("/api/v1/altdata/steam/players");
    $("ad-sm-note").textContent = `${d.provider} · ${d.results.length} listed-name games in the top 100`;
    $("ad-sm-out").innerHTML = `<table>
      <tr><th>Rank</th><th style="text-align:left">Game</th><th style="text-align:left">Ticker</th><th>Playing now</th><th>Weekly peak</th><th>WoW</th></tr>` +
      d.results.map((r) => {
        const delta = r.last_week_rank && r.rank ? r.last_week_rank - r.rank : null;
        return `<tr>
          <td class="mono">${num(r.rank)}</td>
          <td style="text-align:left">${escapeHtml(r.game || "")}</td>
          <td style="text-align:left" class="mono dim">${escapeHtml(r.ticker || "")}</td>
          <td class="mono">${num(r.current_players)}</td>
          <td class="mono dim">${num(r.weekly_peak)}</td>
          <td class="mono ${delta == null || delta === 0 ? "dim" : cls(delta)}">${delta == null ? "-" : delta === 0 ? "=" : (delta > 0 ? "▲" : "▼") + Math.abs(delta)}</td>
        </tr>`;
      }).join("") + `</table>`;
    setStatus("ALT DATA: STEAM READY");
  } catch (e) {
    $("ad-sm-note").textContent = "";
    $("ad-sm-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- github ----------
async function adRunGh() {
  const repos = $("ad-gh-repos").value.trim();
  if (!repos) { $("ad-gh-repos").focus(); return; }
  $("ad-gh-note").textContent = "loading…";
  $("ad-gh-warn").textContent = "";
  setStatus("ALT DATA: GITHUB");
  try {
    const d = await api(`/api/v1/altdata/dev/github?${new URLSearchParams({ repos })}`);
    $("ad-gh-note").textContent = `${d.provider} · ${d.results.length} repos`;
    $("ad-gh-warn").textContent = (d.warnings || []).join(" ");
    $("ad-gh-out").innerHTML = `<table>
      <tr><th style="text-align:left">Repo</th><th>Stars</th><th>Forks</th><th>Open issues</th><th style="text-align:left">Latest release</th><th>Avg gap</th><th>Last push</th></tr>` +
      d.results.map((r) => `<tr>
        <td style="text-align:left"><a href="https://github.com/${escapeHtml(r.repo || "")}" target="_blank" rel="noopener">${escapeHtml(r.repo || "")}</a></td>
        <td class="mono">${num(r.stars)}</td>
        <td class="mono dim">${num(r.forks)}</td>
        <td class="mono dim">${num(r.open_issues)}</td>
        <td style="text-align:left" class="mono dim">${escapeHtml(r.latest_release || "-")}${r.released_at ? ` · ${escapeHtml(r.released_at)}` : ""}</td>
        <td class="mono dim">${r.release_gap_days == null ? "-" : r.release_gap_days + "d"}</td>
        <td class="mono dim">${escapeHtml(r.pushed_at || "-")}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: GITHUB READY");
  } catch (e) {
    $("ad-gh-note").textContent = "";
    $("ad-gh-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- cloudflare radar ----------
async function adRunRadarRank() {
  const domains = $("ad-rd-domains").value.trim();
  if (!domains) { $("ad-rd-domains").focus(); return; }
  $("ad-rd-note").textContent = "loading…";
  setStatus("ALT DATA: RADAR");
  try {
    const qs = new URLSearchParams({ domains, date_range: $("ad-rd-range").value });
    const d = await api(`/api/v1/altdata/web/domain_rank?${qs}`);
    const { labels, series } = pivotSeries(d.results, "domain", "rank");
    drawLine("ad-rd-chart", labels, series);
    $("ad-rd-note").textContent = `${d.provider} · ${series.length} domains · lower rank = more traffic`;
    $("ad-rd-out").innerHTML = "";
    setStatus("ALT DATA: RADAR READY");
  } catch (e) {
    $("ad-rd-note").textContent = "";
    $("ad-rd-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

async function adRunRadarTop() {
  $("ad-rd-note").textContent = "loading top domains…";
  setStatus("ALT DATA: RADAR");
  try {
    const d = await api("/api/v1/altdata/web/top_domains?limit=20");
    $("ad-rd-note").textContent = `${d.provider} · top ${d.results.length}`;
    $("ad-rd-out").innerHTML = `<table>
      <tr><th>Rank</th><th style="text-align:left">Domain</th><th style="text-align:left">Categories</th></tr>` +
      d.results.map((r) => `<tr>
        <td class="mono">${num(r.rank)}</td>
        <td style="text-align:left" class="mono">${escapeHtml(r.domain || "")}</td>
        <td style="text-align:left" class="dim">${escapeHtml(r.categories || "")}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: RADAR READY");
  } catch (e) {
    $("ad-rd-note").textContent = "";
    $("ad-rd-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- stocktwits ----------
async function adRunSt() {
  const symbol = $("ad-st-symbol").value.trim().toUpperCase();
  if (!symbol) { $("ad-st-symbol").focus(); return; }
  $("ad-st-note").textContent = `loading ${symbol}…`;
  setStatus("ALT DATA: STOCKTWITS");
  try {
    const d = await api(`/api/v1/altdata/social/stocktwits?${new URLSearchParams({ symbol })}`);
    const x = d.extra || {};
    $("ad-st-note").textContent = `${d.provider} · ${escapeHtml(x.title || symbol)}`;
    const stats = $("ad-st-stats");
    stats.style.display = "";
    stats.innerHTML =
      `<div class="metric"><div class="k">Watchers</div><div class="v">${num(x.watchlist_count)}</div></div>` +
      `<div class="metric"><div class="k">Bullish tags</div><div class="v pos">${num(x.bullish)}</div></div>` +
      `<div class="metric"><div class="k">Bearish tags</div><div class="v ${x.bearish ? "neg" : ""}">${num(x.bearish)}</div></div>`;
    $("ad-st-out").innerHTML = `<table>
      <tr><th>Time</th><th style="text-align:left">User</th><th style="text-align:left">Tag</th><th style="text-align:left">Message</th></tr>` +
      d.results.slice(0, 20).map((r) => `<tr>
        <td class="mono dim">${escapeHtml(String(r.created_at || "").slice(5))}</td>
        <td style="text-align:left" class="dim">${escapeHtml(r.user || "")}</td>
        <td style="text-align:left" class="${r.sentiment === "Bullish" ? "pos" : r.sentiment === "Bearish" ? "neg" : "dim"}">${escapeHtml(r.sentiment || "-")}</td>
        <td style="text-align:left">${escapeHtml(r.body || "")}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: STOCKTWITS READY");
  } catch (e) {
    $("ad-st-note").textContent = "";
    $("ad-st-stats").style.display = "none";
    $("ad-st-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- nowcasts ----------
async function adRunNowcasts() {
  $("ad-nc-note").textContent = "loading…";
  setStatus("ALT DATA: NOWCASTS");
  const tiles = { gdp: "-", gdpDim: "", cpi: "-", wh: "-", whCls: "" };
  const paint = () => {
    const stats = $("ad-nc-stats");
    stats.style.display = "";
    stats.innerHTML =
      `<div class="metric"><div class="k">GDPNow ${tiles.gdpDim}</div><div class="v">${tiles.gdp}</div></div>` +
      `<div class="metric"><div class="k">${tiles.cpiLabel || "CPI nowcast (MoM)"}</div><div class="v">${tiles.cpi}</div></div>` +
      `<div class="metric"><div class="k">Withheld taxes, 28d YoY</div><div class="v ${tiles.whCls}">${tiles.wh}</div></div>`;
  };
  let failures = [];
  try {
    const g = await api("/api/v1/altdata/nowcast/gdp");
    drawLine("ad-nc-chart-gdp", g.results.map((r) => String(r.date).slice(0, 10)),
      [{ label: "GDPNow (q/q annualized %)", color: PALETTE[0], data: g.results.map((r) => r.gdpnow) }]);
    tiles.gdp = pctNum((g.extra || {}).latest);
    const asOf = new Date((g.extra || {}).as_of + "T12:00:00Z");
    tiles.gdpDim = isNaN(asOf) ? "" : `· Q${Math.floor(asOf.getUTCMonth() / 3) + 1} ${asOf.getUTCFullYear()}`;
  } catch (e) { failures.push("GDPNow: " + e.message); }
  try {
    const c = await api("/api/v1/altdata/nowcast/inflation");
    const latest = (c.extra || {}).latest || {};
    // Once a CPI print lands, only the PCE nowcast remains live for the month.
    const pick = ["CPI Inflation", "PCE Inflation"].find((k) => latest[k] != null);
    const pct2 = (v) => v == null ? "-" : (v >= 0 ? "+" : "") + Number(v).toFixed(2) + "%";
    tiles.cpiLabel = pick === "PCE Inflation" ? "PCE nowcast (MoM)" : "CPI nowcast (MoM)";
    tiles.cpi = pick ? pct2(latest[pick]) : "-";
    $("ad-nc-out").innerHTML = `<table>
      <tr><th style="text-align:left">Cleveland Fed nowcast (month view)</th><th>Latest</th></tr>` +
      Object.entries(latest).map(([name, v]) => `<tr>
        <td style="text-align:left">${escapeHtml(name)}</td>
        <td class="mono">${pct2(v)}</td>
      </tr>`).join("") + `</table>`;
  } catch (e) { failures.push("Cleveland: " + e.message); $("ad-nc-out").innerHTML = ""; }
  try {
    const w = await api("/api/v1/altdata/nowcast/withheld_taxes");
    drawLine("ad-nc-chart-wh", w.results.map((r) => String(r.date).slice(0, 10)),
      [{ label: "withheld taxes, 28-day sum ($B)", color: PALETTE[1],
         data: w.results.map((r) => r.roll28 == null ? null : r.roll28 / 1000) }]);
    const yoy = (w.extra || {}).roll28_yoy_pct;
    tiles.wh = pctNum(yoy);
    tiles.whCls = yoy == null ? "" : cls(yoy);
  } catch (e) { failures.push("Withheld: " + e.message); }
  paint();
  $("ad-nc-note").textContent = failures.length ? failures.join(" · ") : "clevelandfed · fred · treasury";
  setStatus(failures.length ? "ERR: " + failures[0] : "ALT DATA: NOWCASTS READY");
}

// ---------- housing ----------
async function adRunHousingNational() {
  $("ad-hs-note").textContent = "loading…";
  setStatus("ALT DATA: HOUSING");
  try {
    const [rf, mort] = await Promise.all([
      api("/api/v1/altdata/housing/redfin"),
      api("/api/v1/fixedincome/rate/mortgage").catch(() => null),
    ]);
    const x = rf.extra || {};
    let mrate = null;
    if (mort && mort.results && mort.results.length) {
      const last = mort.results[mort.results.length - 1];
      const key = Object.keys(last).find((k) => /30/.test(k) && typeof last[k] === "number")
        || Object.keys(last).find((k) => k !== "date" && typeof last[k] === "number");
      mrate = key ? last[key] : null;
    }
    const stats = $("ad-hs-stats");
    stats.style.display = "";
    stats.innerHTML =
      `<div class="metric"><div class="k">Median sale price</div><div class="v">$${num(x.median_sale_price)} <span class="${x.price_yoy == null ? "dim" : cls(x.price_yoy)}" style="font-size:.7em">${pct(x.price_yoy)}</span></div></div>` +
      `<div class="metric"><div class="k">30Y mortgage</div><div class="v">${mrate == null ? "-" : mrate.toFixed(2) + "%"}</div></div>` +
      `<div class="metric"><div class="k">Asking rent YoY</div><div class="v" id="ad-hs-rent-v">-</div></div>`;
    drawLine("ad-hs-chart-rf", rf.results.map((r) => String(r.date).slice(0, 10)),
      [{ label: "Redfin US median sale price ($, SA 30-day)", color: PALETTE[0],
         data: rf.results.map((r) => r.median_sale_price) }]);
    const recent = rf.results.slice(-8).reverse();
    $("ad-hs-out").innerHTML = `<table>
      <tr><th>Window end</th><th>Median price</th><th>Price YoY</th><th>Homes sold YoY</th><th>Inventory YoY</th><th>Days on mkt</th></tr>` +
      recent.map((r) => `<tr>
        <td class="mono dim">${escapeHtml(String(r.date).slice(0, 10))}</td>
        <td class="mono">$${num(r.median_sale_price)}</td>
        <td class="mono ${r.median_sale_price_yoy == null ? "dim" : cls(r.median_sale_price_yoy)}">${pct(r.median_sale_price_yoy)}</td>
        <td class="mono ${r.homes_sold_yoy == null ? "dim" : cls(r.homes_sold_yoy)}">${pct(r.homes_sold_yoy)}</td>
        <td class="mono ${r.inventory_yoy == null ? "dim" : cls(r.inventory_yoy)}">${pct(r.inventory_yoy)}</td>
        <td class="mono dim">${num(r.median_dom)}</td>
      </tr>`).join("") + `</table>`;
    $("ad-hs-note").textContent = `redfin · through ${String(x.as_of || "").slice(0, 10)}`;
    setStatus("ALT DATA: HOUSING READY");
  } catch (e) {
    $("ad-hs-note").textContent = "";
    $("ad-hs-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

async function adRunHousingZillow() {
  const region = $("ad-hs-region").value.trim() || "United States";
  setStatus("ALT DATA: ZILLOW");
  try {
    const d = await api(`/api/v1/altdata/housing/zillow?${new URLSearchParams({ region })}`);
    const { labels, series } = pivotSeries(d.results, "measure", "value");
    // Home values (~$400k) and rents (~$2k) share one chart only as indexes.
    const indexed = series.map((s) => {
      const base = s.data.find((v) => v != null);
      return { ...s, label: s.label + " (indexed)", data: s.data.map((v) => v == null ? null : v / base * 100) };
    });
    drawLine("ad-hs-chart-zr", labels, indexed);
    const latest = (d.extra || {}).latest || {};
    const rent = (latest.ZORI || {}).yoy_pct;
    const tile = $("ad-hs-rent-v");
    if (tile) {
      tile.textContent = pctNum(rent);
      tile.className = "v " + (rent == null ? "" : cls(rent));
    }
    $("ad-hs-note").textContent = `redfin + zillow · ${escapeHtml((d.extra || {}).region || region)}`;
    setStatus("ALT DATA: HOUSING READY");
  } catch (e) {
    setStatus("ERR: " + e.message);
    $("ad-hs-note").textContent = e.message;
  }
}

// ---------- job postings ----------
async function adRunPostings() {
  const sector = $("ad-jp-sector").value.trim();
  $("ad-jp-note").textContent = sector ? `loading "${sector}" sectors… (large file)` : "loading…";
  setStatus("ALT DATA: POSTINGS");
  try {
    const qs = new URLSearchParams();
    if (sector) qs.set("sector", sector);
    const d = await api(`/api/v1/altdata/labor/job_postings?${qs}`);
    const { labels, series } = pivotSeries(d.results, "series", "index");
    drawLine("ad-jp-chart", labels, series);
    const latest = (d.extra || {}).latest || {};
    $("ad-jp-note").textContent = `${d.provider} · ${series.length} series`;
    $("ad-jp-out").innerHTML = `<table>
      <tr><th style="text-align:left">Series</th><th>Index (Feb 2020 = 100)</th><th>YoY</th></tr>` +
      Object.entries(latest).map(([name, v]) => `<tr>
        <td style="text-align:left">${escapeHtml(name)}</td>
        <td class="mono">${v.index == null ? "-" : v.index}</td>
        <td class="mono ${v.yoy_pct == null ? "dim" : cls(v.yoy_pct)}">${pctNum(v.yoy_pct)}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: POSTINGS READY");
  } catch (e) {
    $("ad-jp-note").textContent = "";
    $("ad-jp-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- steel & comtrade ----------
async function adRunSteel() {
  setStatus("ALT DATA: STEEL");
  try {
    const d = await api("/api/v1/altdata/industry/steel");
    const x = d.extra || {};
    const steel = $("ad-tr-steel");
    steel.style.display = "";
    steel.innerHTML =
      `<div class="metric"><div class="k">Raw steel, wk ${escapeHtml(x.week_ending || "")}</div><div class="v">${num(x.tons)} t <span class="${x.yoy_pct == null ? "dim" : cls(x.yoy_pct)}" style="font-size:.7em">${pctNum(x.yoy_pct)} y/y</span></div></div>` +
      `<div class="metric"><div class="k">Capability utilization</div><div class="v">${x.capability_utilization_pct == null ? "-" : x.capability_utilization_pct + "%"}</div></div>` +
      `<div class="metric"><div class="k">YTD vs last year</div><div class="v ${x.ytd_yoy_pct == null ? "" : cls(x.ytd_yoy_pct)}">${pctNum(x.ytd_yoy_pct)}</div></div>`;
    $("ad-tr-steel-note").textContent = x.wow_pct == null ? "" : `Week over week: ${pctNum(x.wow_pct)} · aisi`;
    setStatus("ALT DATA: STEEL READY");
  } catch (e) {
    $("ad-tr-steel-note").textContent = e.message;
    setStatus("ERR: " + e.message);
  }
}

async function adRunComtrade() {
  const reporter = $("ad-ct-reporter").value;
  const flow = $("ad-ct-flow").value;
  $("ad-tr-tr-note").textContent = `asking Comtrade… (walks back to the newest filed month)`;
  $("ad-ct-warn").textContent = "";
  setStatus("ALT DATA: COMTRADE");
  try {
    const d = await api(`/api/v1/altdata/trade/comtrade?${new URLSearchParams({ reporter, flow })}`);
    const x = d.extra || {};
    const period = String(x.period || "");
    $("ad-tr-tr-note").textContent =
      `${d.provider} · ${reporter} ${flow === "X" ? "exports" : "imports"} · ${period.slice(0, 4)}-${period.slice(4)} · world total $${(x.world_total / 1e9).toFixed(1)}B`;
    $("ad-ct-warn").textContent = (d.warnings || []).join(" ");
    const top = d.results[0] || {};
    $("ad-ct-out").innerHTML = `<table>
      <tr><th style="text-align:left">Partner</th><th>Value</th><th>Share</th><th style="text-align:left"></th></tr>` +
      d.results.map((r) => `<tr>
        <td style="text-align:left">${escapeHtml(r.partner || "")}</td>
        <td class="mono">$${(r.value / 1e9).toFixed(2)}B</td>
        <td class="mono dim">${r.share_pct == null ? "-" : r.share_pct + "%"}</td>
        <td style="text-align:left" class="dim mono">${top.value ? "▪".repeat(Math.max(1, Math.round(r.value / top.value * 30))) : ""}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: COMTRADE READY");
  } catch (e) {
    $("ad-tr-tr-note").textContent = "";
    $("ad-ct-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- political money ----------
async function adRunGov() {
  const recipient = $("ad-gv-recipient").value.trim();
  if (!recipient) { $("ad-gv-recipient").focus(); return; }
  $("ad-gv-note").textContent = `loading ${recipient}…`;
  setStatus("ALT DATA: POLITICAL");
  try {
    const qs = new URLSearchParams({ recipient });
    const [awards, trend] = await Promise.all([
      api(`/api/v1/altdata/gov/awards?${qs}`),
      api(`/api/v1/altdata/gov/spending_trend?${qs}`),
    ]);
    const tx = trend.extra || {};
    drawLine("ad-gv-chart", trend.results.map((r) => r.period),
      [{ label: "contract obligations ($B/qtr)", color: PALETTE[0],
         data: trend.results.map((r) => r.obligations == null ? null : r.obligations / 1e9) }]);
    const stats = $("ad-gv-stats");
    stats.style.display = "";
    stats.innerHTML =
      `<div class="metric"><div class="k">Obligations, ${escapeHtml(tx.latest_period || "latest qtr")}</div><div class="v">$${(tx.latest_obligations / 1e9).toFixed(2)}B <span class="${tx.yoy_pct == null ? "dim" : cls(tx.yoy_pct)}" style="font-size:.7em">${pctNum(tx.yoy_pct)} y/y</span></div></div>` +
      `<div class="metric"><div class="k">Newest award</div><div class="v">${escapeHtml((awards.extra || {}).newest || "-")}</div></div>` +
      `<div class="metric"><div class="k">Lobbying, reported YTD</div><div class="v" id="ad-gv-lobby-v">-</div></div>`;
    $("ad-gv-note").textContent = `usaspending · ${escapeHtml(recipient)}` +
      (tx.running_partial ? " · running qtr charted but excluded from the headline" : "");
    $("ad-gv-out").innerHTML = `<table>
      <tr><th>Start</th><th>Lifetime value</th><th style="text-align:left">Agency</th><th style="text-align:left">Description</th></tr>` +
      awards.results.map((r) => `<tr>
        <td class="mono dim">${escapeHtml(r.start_date || "-")}</td>
        <td class="mono">$${r.amount == null ? "-" : (r.amount / 1e6).toFixed(1) + "M"}</td>
        <td style="text-align:left" class="dim">${escapeHtml(r.sub_agency || r.agency || "-")}</td>
        <td style="text-align:left" class="dim">${escapeHtml(r.description || "-")}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: POLITICAL READY");
  } catch (e) {
    $("ad-gv-note").textContent = "";
    $("ad-gv-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

async function adRunLobby() {
  const client = $("ad-lb-client").value.trim();
  if (!client) { $("ad-lb-client").focus(); return; }
  setStatus("ALT DATA: LOBBYING");
  try {
    const d = await api(`/api/v1/altdata/gov/lobbying?${new URLSearchParams({ client })}`);
    const x = d.extra || {};
    const tile = $("ad-gv-lobby-v");
    if (tile) tile.textContent = "$" + num(x.reported_total);
    $("ad-lb-out").innerHTML = `<table>
      <tr><th style="text-align:left">Period ${x.year || ""}</th><th style="text-align:left">Registrant</th><th>Amount</th><th>Posted</th></tr>` +
      d.results.slice(0, 12).map((r) => `<tr>
        <td style="text-align:left" class="dim">${escapeHtml(r.period || "-")}${/Amendment/i.test(r.type || "") ? " (amended)" : ""}</td>
        <td style="text-align:left">${escapeHtml(r.registrant || "-")}</td>
        <td class="mono">${r.amount == null ? "-" : "$" + num(r.amount)}</td>
        <td class="mono dim">${escapeHtml(r.posted || "-")}</td>
      </tr>`).join("") + `</table>`;
    setStatus("ALT DATA: LOBBYING READY");
  } catch (e) {
    $("ad-lb-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
  }
}

// ---------- bindings ----------
$("ad-wk-run").onclick = adRunWiki;
$("ad-wk-pages").onkeydown = (ev) => { if (ev.key === "Enter") adRunWiki(); };
$("ad-wk-quick").querySelectorAll("[data-ad-page]").forEach((c) => {
  c.onclick = () => adAddPage(c.dataset.adPage);
});
$("ad-lk-run").onclick = adRunLookup;
$("ad-lk-query").onkeydown = (ev) => { if (ev.key === "Enter") adRunLookup(); };
$("ad-tr-run").onclick = adRunTrends;
$("ad-tr-terms").onkeydown = (ev) => { if (ev.key === "Enter") adRunTrends(); };
$("ad-tr-geo").onkeydown = (ev) => { if (ev.key === "Enter") adRunTrends(); };
$("ad-tr-quick").querySelectorAll("[data-ad-terms]").forEach((c) => {
  c.onclick = () => { $("ad-tr-terms").value = c.dataset.adTerms; adRunTrends(); };
});
$("ad-jb-run").onclick = adRunJobs;
$("ad-jb-board").onkeydown = (ev) => { if (ev.key === "Enter") adRunJobs(); };
$("ad-gr-run").onclick = adRunGrid;
$("ad-wx-run").onclick = adRunWx;
$("ad-wx-area").onkeydown = (ev) => { if (ev.key === "Enter") adRunWx(); };
$("ad-cr-run").onclick = adRunCrops;
$("ad-gd-run").onclick = adRunGdelt;
$("ad-gd-query").onkeydown = (ev) => { if (ev.key === "Enter") adRunGdelt(); };
$("ad-gd-quick").querySelectorAll("[data-ad-gd]").forEach((c) => {
  c.onclick = () => { $("ad-gd-query").value = c.dataset.adGd; adRunGdelt(); };
});
$("ad-hn-run").onclick = adRunHn;
$("ad-hn-query").onkeydown = (ev) => { if (ev.key === "Enter") adRunHn(); };
$("ad-hn-quick").querySelectorAll("[data-ad-hn]").forEach((c) => {
  c.onclick = () => { $("ad-hn-query").value = c.dataset.adHn; adRunHn(); };
});
$("ad-gh-run").onclick = adRunGh;
$("ad-gh-repos").onkeydown = (ev) => { if (ev.key === "Enter") adRunGh(); };
$("ad-gh-quick").querySelectorAll("[data-ad-gh]").forEach((c) => {
  c.onclick = () => {
    const repos = $("ad-gh-repos").value.split(",").map((r) => r.trim()).filter(Boolean);
    if (!repos.includes(c.dataset.adGh)) repos.push(c.dataset.adGh);
    $("ad-gh-repos").value = repos.join(", ");
    adRunGh();
  };
});
$("ad-cs-run").onclick = adRunSpend;
$("ad-cs-brand").onkeydown = (ev) => { if (ev.key === "Enter") adRunSpend(); };
$("ad-cs-cmp").onclick = adRunSpendCompare;
$("ad-cs-peers").onkeydown = (ev) => { if (ev.key === "Enter") adRunSpendCompare(); };
$("ad-cs-quick").querySelectorAll("[data-ad-cs]").forEach((c) => {
  c.onclick = () => { $("ad-cs-brand").value = c.dataset.adCs; adRunSpend(); };
});
$("ad-rd-run").onclick = adRunRadarRank;
$("ad-rd-domains").onkeydown = (ev) => { if (ev.key === "Enter") adRunRadarRank(); };
$("ad-rd-top").onclick = adRunRadarTop;
$("ad-st-run").onclick = adRunSt;
$("ad-st-symbol").onkeydown = (ev) => { if (ev.key === "Enter") adRunSt(); };
$("ad-st-quick").querySelectorAll("[data-ad-st]").forEach((c) => {
  c.onclick = () => { $("ad-st-symbol").value = c.dataset.adSt; adRunSt(); };
});
$("ad-hs-run").onclick = adRunHousingZillow;
$("ad-hs-region").onkeydown = (ev) => { if (ev.key === "Enter") adRunHousingZillow(); };
$("ad-hs-quick").querySelectorAll("[data-ad-hs]").forEach((c) => {
  c.onclick = () => { $("ad-hs-region").value = c.dataset.adHs; adRunHousingZillow(); };
});
$("ad-jp-run").onclick = adRunPostings;
$("ad-jp-sector").onkeydown = (ev) => { if (ev.key === "Enter") adRunPostings(); };
$("ad-jp-quick").querySelectorAll("[data-ad-jp]").forEach((c) => {
  c.onclick = () => { $("ad-jp-sector").value = c.dataset.adJp; adRunPostings(); };
});
$("ad-ct-run").onclick = adRunComtrade;
$("ad-gv-run").onclick = () => adRunGov().then(adRunLobby);
$("ad-gv-recipient").onkeydown = (ev) => { if (ev.key === "Enter") adRunGov().then(adRunLobby); };
$("ad-gv-quick").querySelectorAll("[data-ad-gv]").forEach((c) => {
  c.onclick = () => {
    $("ad-gv-recipient").value = c.dataset.adGv;
    $("ad-lb-client").value = c.dataset.adGv;
    adRunGov().then(adRunLobby);
  };
});
$("ad-lb-run").onclick = adRunLobby;
$("ad-lb-client").onkeydown = (ev) => { if (ev.key === "Enter") adRunLobby(); };
$("ad-jb-quick").querySelectorAll("[data-ad-board]").forEach((c) => {
  c.onclick = () => {
    $("ad-jb-board").value = c.dataset.adBoard;
    $("ad-jb-provider").value = c.dataset.adHost;
    adRunJobs();
  };
});

// ---------- sidebar ----------
// The TERMINAL group is plain links (/#view deep links the terminal honours
// on load); this block drives the ON THIS SHEET group — click scrolls to the
// panel, and a scroll spy moves the active mark as the user scrolls.
const adMain = document.querySelector("main.content");
const adSecBtns = [...document.querySelectorAll("[data-ad-sec]")];
const adSetActiveSec = (id) =>
  adSecBtns.forEach((b) => b.classList.toggle("active", b.dataset.adSec === id));
let adSpyHold = 0;
adSecBtns.forEach((b) => {
  b.onclick = () => {
    // Hold the spy while the smooth scroll lands: a click on the last panel
    // may never bring it to the top line, and the spy would undo the choice.
    adSpyHold = Date.now() + 1000;
    adSetActiveSec(b.dataset.adSec);
    $(b.dataset.adSec).scrollIntoView({ behavior: "smooth", block: "start" });
  };
});
let adSpyQueued = false;
adMain.addEventListener("scroll", () => {
  if (adSpyQueued || Date.now() < adSpyHold) return;
  adSpyQueued = true;
  requestAnimationFrame(() => {
    adSpyQueued = false;
    // Active = the last panel whose top has passed a line just below the
    // top of the pane.
    const line = adMain.getBoundingClientRect().top + 140;
    let current = adSecBtns[0].dataset.adSec;
    adSecBtns.forEach((b) => {
      if ($(b.dataset.adSec).getBoundingClientRect().top <= line) current = b.dataset.adSec;
    });
    adSetActiveSec(current);
  });
});

// ---------- boot ----------
// The sheet has no auth screen of its own: it rides the terminal's session.
// Google Trends is never fetched at boot — it waits for a press.
(async function boot() {
  if (!token) {
    const msg = `<div class="empty">Not signed in. <a href="/">Open the terminal</a>, log in, then reload this sheet.</div>`;
    ["ad-cs-out", "ad-wk-out", "ad-jb-out", "ad-ts-out", "ad-rl-out", "ad-pt-out",
     "ad-wn-out", "ad-sm-out", "ad-st-out", "ad-nc-out", "ad-hs-out", "ad-jp-out",
     "ad-ct-out", "ad-gv-out"].forEach((id) => { $(id).innerHTML = msg; });
    setStatus("SIGNED OUT");
    return;
  }
  try {
    const me = await api("/api/auth/me");
    $("who").textContent = `${me.username} · alt data`;
  } catch (e) {
    $("ad-wk-out").innerHTML = `<div class="empty">${escapeHtml(e.message)}</div>`;
    setStatus("ERR: " + e.message);
    return;
  }
  adRunSpend();
  adRunWiki();
  adRunJobs();
  adRunTsa();
  adRunRail();
  adRunPorts();
  adRunWarn();
  adRunSteam();
  adRunSt();
  adRunNowcasts();
  // Zillow fills the asking-rent tile inside the stats block the national
  // loader builds, so it must run after that block exists — same for the
  // lobbying tile inside the political stats block.
  adRunHousingNational().then(adRunHousingZillow);
  adRunPostings();
  adRunSteel();
  adRunGov().then(adRunLobby);
})();
