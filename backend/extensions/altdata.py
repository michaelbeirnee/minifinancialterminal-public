"""Alt-data menu: attention proxies and hiring momentum.

What the crowd is reading (Wikipedia pageviews), what it is searching for
(Google Trends) and who is actually hiring (public Greenhouse/Lever job
boards) — the free alternative-data trio behind the /altdata sheet.
"""
from __future__ import annotations

from typing import List, Optional

import pandas as pd

from ..core.errors import EmptyDataError
from ..core.models import Result
from ..core.registry import command, resolve_provider
from ..core.utils import date_window
from ..providers import attention, consumer, digital, fred, macro_alt, physical, political

TRENDS_NOTE = (
    "Google Trends has no official API; this speaks the unofficial pytrends endpoint. "
    "Values are relative (0-100) within one query and the endpoint rate-limits hard."
)


def _titles(raw: str, limit: int = 10) -> List[str]:
    """Split a list of article titles.

    Canonical titles carry commas ("Tesla, Inc."), so ``|`` is the separator
    whenever one is present; a plain comma list still works for simple titles.
    """
    sep = "|" if "|" in raw else ","
    return [p.strip() for p in raw.split(sep) if p.strip()][:limit]


@command("/altdata/wiki/views", providers=("wikimedia",),
         summary="Daily Wikipedia pageviews per article — a retail-attention proxy")
def wiki_views(pages: str = "Nvidia", start_date: Optional[str] = None,
               end_date: Optional[str] = None, provider: Optional[str] = None) -> Result:
    """Human (non-bot) daily views. ``pages`` takes canonical article titles
    separated by ``|`` ("Nvidia | Tesla, Inc."), not tickers — the metrics API
    does not follow redirects. Resolve names with ``/altdata/wiki/search``.
    """
    src = resolve_provider(provider, ("wikimedia",))
    start, end = date_window(start_date, end_date, default_days=90)
    frames, warnings = [], []
    for page in _titles(pages):
        try:
            frames.append(attention.wiki_pageviews(
                page, start.strftime("%Y%m%d"), end.strftime("%Y%m%d")))
        except Exception as exc:  # noqa: BLE001 - one bad title must not sink the rest
            warnings.append("{}: {}".format(page, exc))
    if not frames:
        raise EmptyDataError("No pageviews. {}".format("; ".join(warnings)))
    df = pd.concat(frames).sort_values(["date", "page"]).reset_index(drop=True)
    return Result(df, provider=src, warnings=warnings, index_name="date")


@command("/altdata/wiki/search", providers=("wikimedia",),
         summary="Resolve a company or product name to Wikipedia article titles")
def wiki_search(query: str = "Nvidia", limit: int = 10, provider: Optional[str] = None) -> Result:
    src = resolve_provider(provider, ("wikimedia",))
    return Result(attention.wiki_search(query, limit=limit), provider=src)


@command("/altdata/trends/interest", providers=("google",),
         summary="Google Trends interest over time (unofficial endpoint, rate-limited)")
def trends_interest(terms: str = "nvidia", timeframe: str = "today 12-m",
                    geo: Optional[str] = None, provider: Optional[str] = None) -> Result:
    """Up to 5 comma-separated terms; ``geo`` is an ISO country code, blank = worldwide."""
    src = resolve_provider(provider, ("google",))
    wanted = [t.strip() for t in terms.replace(";", ",").split(",") if t.strip()]
    if not wanted:
        raise EmptyDataError("No search terms given")
    warnings = [TRENDS_NOTE]
    if len(wanted) > 5:
        warnings.append("Google Trends compares at most 5 terms; dropped: {}".format(
            ", ".join(wanted[5:])))
    df = attention.trends_interest(tuple(wanted[:5]), timeframe=timeframe, geo=(geo or "").strip())
    return Result(df, provider=src, warnings=warnings, index_name="date",
                  extra={"timeframe": timeframe, "geo": (geo or "").strip() or "worldwide"})


@command("/altdata/jobs/board", providers=("greenhouse", "lever"),
         summary="Open roles on a company's public job board — a hiring-momentum signal")
def jobs_board(board: str = "stripe", provider: Optional[str] = None) -> Result:
    """``board`` is the careers-page slug — boards.greenhouse.io/<board> or
    jobs.lever.co/<board>. Greenhouse rows date by last update, Lever rows by
    posting date, so "newest" reads slightly differently across the two.
    """
    src = resolve_provider(provider, ("greenhouse", "lever"))
    df = attention.greenhouse_board(board) if src == "greenhouse" else attention.lever_postings(board)
    df = df.sort_values("posted", ascending=False, na_position="last").reset_index(drop=True)
    by_dept = {k: int(v) for k, v in
               df["department"].fillna("(unassigned)").value_counts().items()}
    posted = df["posted"].dropna()
    return Result(df, provider=src, extra={
        "board": board.strip().lower(),
        "total": int(len(df)),
        "departments": len([k for k in by_dept if k != "(unassigned)"]),
        "by_department": by_dept,
        "newest": posted.max() if not posted.empty else None,
    })


# --------------------------------------------------------------------------- #
# Physical-economy nowcasts
# --------------------------------------------------------------------------- #
@command("/altdata/travel/tsa", providers=("tsa",),
         summary="Daily TSA checkpoint throughput — air-travel demand, this year vs last")
def tsa_throughput(provider: Optional[str] = None) -> Result:
    """One row per day for the current and prior calendar year, with a
    same-weekday year-over-year ratio (matched 364 days back) where both exist."""
    src = resolve_provider(provider, ("tsa",))
    this_year = physical.tsa_throughput()
    warnings = []
    try:
        prior = physical.tsa_throughput(pd.Timestamp("today").year - 1)
    except Exception as exc:  # noqa: BLE001 - the current year alone still draws
        prior, warnings = pd.DataFrame(columns=["date", "travelers"]), [str(exc)]
    df = pd.concat([prior, this_year]).drop_duplicates("date").sort_values("date")
    by_date = dict(zip(df["date"], df["travelers"]))
    df["yoy_pct"] = [
        (t / by_date[d - pd.Timedelta(days=364)] - 1) * 100
        if by_date.get(d - pd.Timedelta(days=364)) else None
        for d, t in zip(df["date"], df["travelers"])
    ]
    last7 = this_year["travelers"].tail(7)
    yoy7 = df["yoy_pct"].dropna().tail(7)
    return Result(df.reset_index(drop=True), provider=src, warnings=warnings,
                  index_name="date", extra={
                      "latest_day": str(this_year["date"].iloc[-1].date()),
                      "latest_travelers": int(this_year["travelers"].iloc[-1]),
                      "avg7": int(last7.mean()),
                      "avg7_yoy_pct": round(float(yoy7.mean()), 1) if len(yoy7) else None,
                  })


@command("/altdata/rail/weekly", providers=("aar",),
         summary="AAR weekly rail traffic — carloads and intermodal with the commodity movers")
def rail_weekly(provider: Optional[str] = None) -> Result:
    """The last ~10 weekly releases; ``extra`` carries the latest week's named
    commodity-group movers (AAR names the largest movers, not all 10 groups)."""
    src = resolve_provider(provider, ("aar",))
    weeks, movers = physical.rail_weekly()
    return Result(weeks, provider=src, index_name="week_ending", extra={
        "week_ending": str(weeks["week_ending"].iloc[-1].date()),
        "movers": movers.to_dict("records"),
    })


@command("/altdata/ports/la_teu", providers=("portla",),
         summary="Port of Los Angeles monthly container volumes, this year and last")
def ports_la_teu(year: Optional[int] = None, provider: Optional[str] = None) -> Result:
    """``yoy_pct`` is the port's own prior-year change column."""
    src = resolve_provider(provider, ("portla",))
    year = int(year or pd.Timestamp("today").year)
    frames, warnings = [], []
    for y in (year - 1, year):
        try:
            frames.append(physical.port_la_teu(y))
        except Exception as exc:  # noqa: BLE001 - January has no current-year table yet
            warnings.append("{}: {}".format(y, exc))
    if not frames:
        raise EmptyDataError("No TEU statistics. {}".format("; ".join(warnings)))
    return Result(pd.concat(frames).reset_index(drop=True), provider=src, warnings=warnings)


@command("/altdata/warn/notices", providers=("edd",),
         summary="California WARN notices — layoff filings ahead of the claims data")
def warn_notices(limit: int = 60, provider: Optional[str] = None) -> Result:
    """California only: the one big state publishing a stable machine-readable
    workbook. The file covers the running July-June fiscal year."""
    src = resolve_provider(provider, ("edd",))
    df = physical.warn_california()
    cutoff30 = str((pd.Timestamp("today") - pd.Timedelta(days=30)).date())
    cutoff90 = str((pd.Timestamp("today") - pd.Timedelta(days=90)).date())
    win30 = df[df["notice_date"] >= cutoff30]
    win90 = df[df["notice_date"] >= cutoff90]
    return Result(df.head(max(1, limit)), provider=src, extra={
        "notices_30d": int(len(win30)),
        "workers_30d": int(win30["employees"].fillna(0).sum()),
        "notices_90d": int(len(win90)),
        "workers_90d": int(win90["employees"].fillna(0).sum()),
        "total_in_file": int(len(df)),
    })


@command("/altdata/grid/load", providers=("ercot", "caiso", "entsoe"),
         summary="Grid demand: 5-minute US operators (no key) or hourly EU zones (free ENTSO-E key)")
def grid_load(zone: str = "DE", provider: Optional[str] = None) -> Result:
    """``zone`` applies to ENTSO-E only (DE, FR, ES, IT, NL, PL)."""
    src = resolve_provider(provider, ("ercot", "caiso", "entsoe"))
    if src == "entsoe":
        return Result(macro_alt.entsoe_load(zone), provider=src, extra={"zone": zone.upper()})
    df = physical.ercot_load() if src == "ercot" else physical.caiso_load()
    return Result(df, provider=src)


@command("/altdata/grid/fuel_mix", providers=("ercot", "caiso"),
         summary="Latest generation by fuel on the ERCOT or CAISO grid")
def grid_fuel_mix(provider: Optional[str] = None) -> Result:
    src = resolve_provider(provider, ("ercot", "caiso"))
    df = physical.ercot_fuel_mix() if src == "ercot" else physical.caiso_fuel_mix()
    total = float(df[df["mw"] > 0]["mw"].sum()) or 1.0
    df["share_pct"] = (df["mw"].clip(lower=0) / total * 100).round(1)
    return Result(df, provider=src, extra={"as_of": df["as_of"].iloc[0],
                                           "total_mw": int(total)})


@command("/altdata/weather/alerts", providers=("nws",),
         summary="Active National Weather Service alerts for one state")
def weather_alerts(area: str = "TX", provider: Optional[str] = None) -> Result:
    """``area`` is a two-letter state or marine area code. Zero rows is the
    good outcome — it means nothing is being warned about."""
    src = resolve_provider(provider, ("nws",))
    df = physical.weather_alerts(area)
    return Result(df, provider=src, extra={"area": area.strip().upper(),
                                           "active": int(len(df))})


@command("/altdata/crops/progress", providers=("nass",),
         summary="USDA weekly national crop condition (needs the free NASS key)")
def crops_progress(commodity: str = "CORN", year: Optional[int] = None,
                   provider: Optional[str] = None) -> Result:
    src = resolve_provider(provider, ("nass",))
    df = physical.crop_progress(commodity, int(year) if year else None)
    return Result(df, provider=src, index_name="week_ending",
                  extra={"commodity": commodity.strip().upper()})


# --------------------------------------------------------------------------- #
# Digital attention
# --------------------------------------------------------------------------- #
@command("/altdata/geo/gdelt", providers=("gdelt",),
         summary="GDELT global news volume and tone for any query — machine-readable geopolitics")
def geo_gdelt(query: str = "tariffs", timespan: str = "1m",
              provider: Optional[str] = None) -> Result:
    """``volume_pct`` is the share of all global coverage GDELT monitors;
    ``tone`` is average sentiment (negative = darker). Timespans: 24h, 1w, 1m, 3m, 1y.
    GDELT allows one request every 5 seconds — the client spaces calls out."""
    src = resolve_provider(provider, ("gdelt",))
    df = digital.gdelt_timeline(query, timespan)
    return Result(df, provider=src, index_name="date",
                  extra={"query": query, "timespan": timespan})


@command("/altdata/hn/mentions", providers=("hackernews",),
         summary="Hacker News story counts over time for a query, plus the top stories")
def hn_mentions(query: str = "nvidia", days: int = 90,
                provider: Optional[str] = None) -> Result:
    src = resolve_provider(provider, ("hackernews",))
    weekly, top, total = digital.hn_mentions(query, days=max(7, int(days)))
    warnings = []
    if total > 1000:
        warnings.append(
            "{} stories match but counts bucket the newest 1000 — early weeks undercount.".format(total))
    return Result(weekly, provider=src, warnings=warnings,
                  extra={"query": query, "total_hits": total,
                         "top": top.to_dict("records")})


@command("/altdata/steam/players", providers=("steam",),
         summary="Live Steam player counts for listed gaming names")
def steam_players(provider: Optional[str] = None) -> Result:
    """Steam's most-played chart filtered to games mapped to their publishers'
    tickers, with live concurrent counts — near-real-time engagement."""
    src = resolve_provider(provider, ("steam",))
    return Result(digital.steam_players(), provider=src)


@command("/altdata/dev/github", providers=("github",),
         summary="GitHub adoption snapshot and release cadence for dev-tool repos")
def dev_github(repos: str = "mongodb/mongo,DataDog/datadog-agent,cloudflare/workerd",
               provider: Optional[str] = None) -> Result:
    """Keyless GitHub allows 60 requests/hour (each repo costs two); a free
    token in MFT_GITHUB_TOKEN lifts that to 5k."""
    src = resolve_provider(provider, ("github",))
    rows, warnings = [], []
    for repo in [r.strip() for r in repos.split(",") if r.strip()][:10]:
        try:
            rows.append(digital.github_repo(repo))
        except Exception as exc:  # noqa: BLE001 - one bad slug must not sink the rest
            warnings.append("{}: {}".format(repo, exc))
    if not rows:
        raise EmptyDataError("No repos answered. {}".format("; ".join(warnings)))
    return Result(rows, provider=src, warnings=warnings)


@command("/altdata/web/top_domains", providers=("cloudflare",),
         summary="Cloudflare Radar's most-visited domains (needs the free Radar token)")
def web_top_domains(limit: int = 20, provider: Optional[str] = None) -> Result:
    src = resolve_provider(provider, ("cloudflare",))
    return Result(digital.radar_top_domains(min(max(int(limit), 5), 100)), provider=src)


@command("/altdata/web/domain_rank", providers=("cloudflare",),
         summary="Domain-rank history from Cloudflare Radar — a falling rank is rising traffic")
def web_domain_rank(domains: str = "openai.com", date_range: str = "12w",
                    provider: Optional[str] = None) -> Result:
    """``date_range`` takes Radar's own tokens: 7d, 14d, 28d, 12w, 24w, 52w."""
    src = resolve_provider(provider, ("cloudflare",))
    wanted = tuple(d.strip() for d in domains.split(",") if d.strip())[:10]
    if not wanted:
        raise EmptyDataError("No domains given")
    return Result(digital.radar_domain_rank(wanted, date_range), provider=src,
                  index_name="date", extra={"date_range": date_range})


@command("/altdata/social/stocktwits", providers=("stocktwits",),
         summary="Stocktwits symbol stream with the crowd's own bull/bear tags")
def social_stocktwits(symbol: str = "NVDA", provider: Optional[str] = None) -> Result:
    """The public symbol stream (verified open 2026-09; Reddit's public JSON is
    hard-blocked without a registered OAuth app, so there is no Reddit command)."""
    src = resolve_provider(provider, ("stocktwits",))
    df, meta = digital.stocktwits_stream(symbol)
    return Result(df, provider=src, extra=meta)


# --------------------------------------------------------------------------- #
# Macro nowcasts, housing, postings, steel, trade
# --------------------------------------------------------------------------- #
@command("/altdata/nowcast/inflation", providers=("clevelandfed",),
         summary="Cleveland Fed daily inflation nowcast — CPI and PCE before the print")
def nowcast_inflation(view: str = "month", provider: Optional[str] = None) -> Result:
    """``view``: month (MoM %), quarter (annualized) or year (YoY %)."""
    src = resolve_provider(provider, ("clevelandfed",))
    df = macro_alt.cleveland_nowcast(view)
    latest = {name: round(float(grp["value"].iloc[-1]), 2)
              for name, grp in df.groupby("series", sort=False)}
    return Result(df, provider=src, extra={"view": view, "latest": latest})


@command("/altdata/nowcast/gdp", providers=("fred",),
         summary="Atlanta Fed GDPNow — the running estimate of current-quarter GDP growth")
def nowcast_gdp(start_date: Optional[str] = None, provider: Optional[str] = None) -> Result:
    src = resolve_provider(provider, ("fred",))
    start = start_date or str((pd.Timestamp("today") - pd.Timedelta(days=730)).date())
    raw = fred.series("GDPNOW", start_date=start).reset_index()
    value_col = next((c for c in raw.columns if c.lower() != "date"), None)
    if value_col is None or raw.empty:
        raise EmptyDataError("FRED returned no GDPNOW observations")
    df = pd.DataFrame({"date": raw["date"], "gdpnow": raw[value_col]}).dropna()
    return Result(df, provider=src, index_name="date", extra={
        "latest": round(float(df["gdpnow"].iloc[-1]), 2),
        "as_of": str(pd.Timestamp(df["date"].iloc[-1]).date()),
    })


@command("/altdata/nowcast/withheld_taxes", providers=("treasury",),
         summary="Daily withheld income/FICA taxes — labor income in near-real time")
def nowcast_withheld(provider: Optional[str] = None) -> Result:
    """Rows carry the daily deposit and a trailing 28-day sum (both $ millions);
    the year-over-year growth of that sum is the wage-bill nowcast."""
    src = resolve_provider(provider, ("treasury",))
    raw = macro_alt.dts_withheld()
    s = raw.set_index(pd.to_datetime(raw["date"]))["amount"].sort_index()
    roll = s.rolling("28D").sum()
    df = pd.DataFrame({"date": roll.index.strftime("%Y-%m-%d"),
                       "amount": s.values, "roll28": roll.values})
    df = df[df["date"] >= str((s.index.min() + pd.Timedelta(days=28)).date())]
    past = roll[roll.index <= roll.index[-1] - pd.Timedelta(days=364)]
    yoy = (float(roll.iloc[-1]) / float(past.iloc[-1]) - 1) * 100 if len(past) else None
    return Result(df.reset_index(drop=True), provider=src, index_name="date", extra={
        "latest_roll28": int(roll.iloc[-1]),
        "roll28_yoy_pct": round(yoy, 1) if yoy is not None else None,
    })


@command("/altdata/housing/redfin", providers=("redfin",),
         summary="Redfin national market tracker — prices, sales, inventory, weekly cadence")
def housing_redfin(provider: Optional[str] = None) -> Result:
    """Seasonally adjusted 30-day rolling windows; the *_yoy columns are fractions."""
    src = resolve_provider(provider, ("redfin",))
    df = macro_alt.redfin_national().tail(130).reset_index(drop=True)
    last = df.iloc[-1]
    return Result(df, provider=src, index_name="date", extra={
        "as_of": str(last["date"]),
        "median_sale_price": last.get("median_sale_price"),
        "price_yoy": last.get("median_sale_price_yoy"),
        "homes_sold_yoy": last.get("homes_sold_yoy"),
        "inventory_yoy": last.get("inventory_yoy"),
        "median_dom": last.get("median_dom"),
    })


@command("/altdata/housing/zillow", providers=("zillow",),
         summary="Zillow ZHVI home values and ZORI asking rents for any metro")
def housing_zillow(region: str = "United States", provider: Optional[str] = None) -> Result:
    src = resolve_provider(provider, ("zillow",))
    df = macro_alt.zillow_series(region)
    latest = {}
    for measure, grp in df.groupby("measure"):
        vals = grp.sort_values("date")["value"]
        yoy = (float(vals.iloc[-1]) / float(vals.iloc[-13]) - 1) * 100 if len(vals) >= 13 else None
        latest[measure] = {"value": round(float(vals.iloc[-1])),
                           "yoy_pct": round(yoy, 1) if yoy is not None else None}
    return Result(df, provider=src, index_name="date",
                  extra={"region": df["region"].iloc[0], "latest": latest})


@command("/altdata/labor/job_postings", providers=("indeed",),
         summary="Indeed Hiring Lab US job-postings index (Feb 2020 = 100), daily")
def labor_job_postings(sector: Optional[str] = None, provider: Optional[str] = None) -> Result:
    """Without ``sector``: seasonally adjusted total and new postings. With one
    ("software", "nursing", "banking"): every sector whose name matches."""
    src = resolve_provider(provider, ("indeed",))
    df = macro_alt.hiring_lab(sector)
    cutoff = str((pd.Timestamp("today") - pd.Timedelta(days=730)).date())
    df = df[df["date"] >= cutoff].reset_index(drop=True)
    latest = {}
    for name, grp in df.groupby("series"):
        vals = grp.sort_values("date")["index"]
        prior = grp[grp["date"] <= str((pd.Timestamp("today") - pd.Timedelta(days=365)).date())]
        yoy = (float(vals.iloc[-1]) / float(prior["index"].iloc[-1]) - 1) * 100 if len(prior) else None
        latest[name] = {"index": round(float(vals.iloc[-1]), 1),
                        "yoy_pct": round(yoy, 1) if yoy is not None else None}
    return Result(df, provider=src, index_name="date", extra={"latest": latest})


@command("/altdata/industry/steel", providers=("aisi",),
         summary="AISI weekly US raw steel production and capability utilization")
def industry_steel(provider: Optional[str] = None) -> Result:
    src = resolve_provider(provider, ("aisi",))
    row = macro_alt.aisi_steel()
    return Result([row], provider=src, extra=row)


@command("/altdata/trade/comtrade", providers=("comtrade",),
         summary="UN Comtrade: a reporter's newest filed month with its top partners")
def trade_comtrade(reporter: str = "korea", flow: str = "X",
                   provider: Optional[str] = None) -> Result:
    """Keyless public preview with a real reporting lag — the provider walks
    back from three months ago to the newest month the reporter filed.
    ``reporter``: a name (korea, china, germany, japan, vietnam, usa, india,
    mexico, brazil) or a numeric UN country code. ``flow``: X or M."""
    src = resolve_provider(provider, ("comtrade",))
    key = reporter.strip().lower()
    code = macro_alt.REPORTERS.get(key) or (int(key) if key.isdigit() else None)
    if code is None:
        raise EmptyDataError("Unknown reporter {!r}. Known: {}".format(
            reporter, ", ".join(sorted(macro_alt.REPORTERS))))
    period, world, partners = macro_alt.comtrade_latest(code, flow.strip().upper())
    return Result(partners, provider=src,
                  warnings=["Reporters file to the UN months late — {} is the newest "
                            "month this reporter has filed.".format(period)],
                  extra={"reporter": key, "period": period, "flow": flow.strip().upper(),
                         "world_total": world})


# --------------------------------------------------------------------------- #
# Political money
# --------------------------------------------------------------------------- #
@command("/altdata/gov/awards", providers=("usaspending",),
         summary="Newest federal contract awards naming a recipient — fiscal policy as data")
def gov_awards(recipient: str = "lockheed martin", months: int = 6,
               limit: int = 15, provider: Optional[str] = None) -> Result:
    """``amount`` is each award's cumulative obligated value, not the newest
    action's size — a decades-old IDV shows its lifetime total."""
    src = resolve_provider(provider, ("usaspending",))
    df = political.usaspending_awards(recipient, months=max(1, int(months)),
                                      limit=min(max(int(limit), 5), 50))
    # Option periods can carry start dates years out; a "newest award" of 2030
    # reads as nonsense, so anything starting beyond next quarter is set aside.
    horizon = str((pd.Timestamp("today") + pd.Timedelta(days=92)).date())
    far_out = df[df["start_date"] > horizon]
    df = df[df["start_date"] <= horizon].reset_index(drop=True)
    if df.empty:
        raise EmptyDataError("Only far-future option periods matched {!r}".format(recipient))
    warnings = []
    if len(far_out):
        warnings.append("{} award(s) starting beyond next quarter excluded.".format(len(far_out)))
    return Result(df, provider=src, warnings=warnings, extra={
        "recipient": recipient, "months": int(months),
        "newest": df["start_date"].dropna().max(),
    })


@command("/altdata/gov/spending_trend", providers=("usaspending",),
         summary="Quarterly federal contract obligations to a recipient — the award-flow series")
def gov_spending_trend(recipient: str = "lockheed martin",
                       provider: Optional[str] = None) -> Result:
    """The headline compares the latest *complete* fiscal quarter against the
    same quarter one year back — the running quarter is partial by construction,
    and DoD reports awards with up to a 90-day delay on top of that."""
    src = resolve_provider(provider, ("usaspending",))
    df = political.usaspending_trend(recipient)
    today = pd.Timestamp("today")
    run_fy = today.year + 1 if today.month >= 10 else today.year
    run_q = (today.month - 10) % 12 // 3 + 1
    complete = df[~((df["fiscal_year"] == run_fy) & (df["quarter"] == run_q))]
    last = (complete if len(complete) else df).iloc[-1]
    prior = df[(df["fiscal_year"] == last["fiscal_year"] - 1)
               & (df["quarter"] == last["quarter"])]
    yoy = (float(last["obligations"]) / float(prior["obligations"].iloc[0]) - 1) * 100 \
        if len(prior) and prior["obligations"].iloc[0] else None
    return Result(df, provider=src, extra={
        "recipient": recipient,
        "latest_period": last["period"],
        "latest_obligations": float(last["obligations"] or 0),
        "yoy_pct": round(yoy, 1) if yoy is not None else None,
        "running_partial": bool(len(complete) != len(df)),
    })


@command("/altdata/gov/lobbying", providers=("senatelda",),
         summary="Senate LDA lobbying filings for a client — who they pay to work Washington")
def gov_lobbying(client: str = "nvidia", year: Optional[int] = None,
                 provider: Optional[str] = None) -> Result:
    """Amended filings can repeat a period, so the reported total is indicative."""
    src = resolve_provider(provider, ("senatelda",))
    df, meta = political.lobbying_filings(client, int(year) if year else None)
    return Result(df, provider=src, extra={"client": client, **meta})


# --------------------------------------------------------------------------- #
# Consumer card spend — the Facteus free brand panel
# --------------------------------------------------------------------------- #
SPEND_LAG_NOTE = (
    "Facteus's free layer trails the present by roughly a quarter — the 'updated' "
    "stamp is the panel's own refresh date. Read it as comps history, not a nowcast."
)


@command("/altdata/spend/brands", providers=("facteus",),
         summary="The Facteus free card panel's brand→ticker map (~266 brands)")
def spend_brands(query: str = "", provider: Optional[str] = None) -> Result:
    """Without ``query``: the whole map. With one: brands whose name or ticker
    contains it. ``brand_id`` is what the other spend commands resolve to."""
    src = resolve_provider(provider, ("facteus",))
    df = consumer.brands()
    q = query.strip().upper()
    if q:
        df = df[df["brand"].str.upper().str.contains(q, regex=False)
                | df["ticker"].fillna("").str.upper().str.contains(q, regex=False)]
        df = df.reset_index(drop=True)
    if df.empty:
        raise EmptyDataError("No Facteus brand matches {!r}".format(query))
    return Result(df, provider=src, extra={"total": int(len(df))})


@command("/altdata/spend/brand", providers=("facteus",),
         summary="Monthly card spend for one brand — panel sales, YoY sales and transactions")
def spend_brand(brand: str = "CMG", provider: Optional[str] = None) -> Result:
    """``brand`` is a ticker or name from ``/altdata/spend/brands``.
    ``sales_usd`` is Facteus's panel-extrapolated total, so read levels as
    scaled estimates and the YoY columns as the signal."""
    src = resolve_provider(provider, ("facteus",))
    hit = consumer.resolve_brand(brand)
    df = consumer.brand_monthly(int(hit["brand_id"]))
    warnings = [SPEND_LAG_NOTE]
    meta, charts = {}, {}
    try:
        meta, charts = consumer.brand_bundle(int(hit["brand_id"]))
    except Exception as exc:  # noqa: BLE001 - the monthly read stands on its own
        warnings.append("insights bundle unavailable: {}".format(exc))
    aov = charts.get("aov_comparison") or {}
    yoy_tail = df["sales_yoy_pct"].dropna()
    return Result(df, provider=src, warnings=warnings, index_name="month", extra={
        "brand": hit["brand"], "ticker": hit.get("ticker"),
        "brand_id": int(hit["brand_id"]),
        "updated": meta.get("updated"),
        "latest_month": df["month"].iloc[-1],
        "latest_sales_usd": int(df["sales_usd"].dropna().iloc[-1])
        if df["sales_usd"].notna().any() else None,
        "latest_sales_yoy_pct": float(yoy_tail.iloc[-1]) if len(yoy_tail) else None,
        "latest_txn_yoy_pct": float(df["txn_yoy_pct"].dropna().iloc[-1])
        if df["txn_yoy_pct"].notna().any() else None,
        "aov_company": (aov.get("company") or [None])[-1],
        "aov_category": (aov.get("category") or [None])[-1],
    })


@command("/altdata/spend/compare", providers=("facteus",),
         summary="YoY card-spend growth for several brands on one axis")
def spend_compare(brands: str = "CMG, CAVA", metric: str = "sales",
                  provider: Optional[str] = None) -> Result:
    """Up to 5 comma-separated tickers/names. ``metric``: sales or transactions."""
    src = resolve_provider(provider, ("facteus",))
    chart = {"sales": "yoy_sales_change",
             "transactions": "yoy_transactions_change"}.get(metric.strip().lower())
    if not chart:
        raise EmptyDataError("metric must be 'sales' or 'transactions'")
    wanted = [b.strip() for b in brands.split(",") if b.strip()]
    if len(wanted) < 2:
        raise EmptyDataError("Give at least two brands (one brand: /altdata/spend/brand)")
    warnings = [SPEND_LAG_NOTE]
    if len(wanted) > 5:
        warnings.append("Comparing the first 5; dropped: {}".format(", ".join(wanted[5:])))
    hits = [consumer.resolve_brand(b) for b in wanted[:5]]
    df = consumer.brand_compare([int(h["brand_id"]) for h in hits], chart)
    return Result(df, provider=src, warnings=warnings, index_name="month", extra={
        "metric": metric.strip().lower(),
        "brands": {h["brand"]: h.get("ticker") for h in hits},
    })


@command("/altdata/spend/share", providers=("facteus",),
         summary="Quarterly category market share — a brand against its named competitors")
def spend_share(brand: str = "CMG", provider: Optional[str] = None) -> Result:
    """Share of panel spend within Facteus's category for the brand, quarterly.
    The competitor set is Facteus's own — the dashboard names who it compares."""
    src = resolve_provider(provider, ("facteus",))
    hit = consumer.resolve_brand(brand)
    df = consumer.brand_share(int(hit["brand_id"]))
    latest_q = df["quarter"].iloc[-1] if len(df) else None
    latest = {r["brand"]: r["share_pct"]
              for r in df[df["quarter"] == latest_q].to_dict("records")} if latest_q else {}
    return Result(df, provider=src, warnings=[SPEND_LAG_NOTE], extra={
        "brand": hit["brand"], "ticker": hit.get("ticker"),
        "latest_quarter": latest_q, "latest_share": latest,
        "competitors": sorted(c for c in df["brand"].unique() if c != hit["brand"]),
    })
