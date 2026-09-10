"""Physical-economy nowcast providers: planes, trains, boxes, layoffs, power, weather, crops.

The daily-or-weekly pulse of the real economy from free primary sources:

* TSA checkpoint throughput (daily air travel, HTML table)
* AAR weekly rail traffic (templated press releases via the category feed)
* Port of Los Angeles container counts (monthly TEU tables; Long Beach's site
  sits behind a WAF that 403s automated clients, so LA carries the read)
* California WARN notices (the EDD's running fiscal-year workbook — the one
  big state with a stable, machine-readable file)
* ERCOT and CAISO grid dashboards (5-minute load and fuel mix, no key;
  PJM and ENTSO-E want registered keys, so they are out of scope here)
* NWS active weather alerts (api.weather.gov, no key)
* USDA NASS Quick Stats crop condition (the one source here wanting a key —
  free and instant at quickstats.nass.usda.gov/api)
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import List, Optional, Tuple

import pandas as pd

from ..config import settings
from ..core.caching import TTL_DAILY, TTL_FUNDAMENTAL, TTL_QUOTE
from ..core.errors import EmptyDataError, ProviderError
from ..core.http import fetch, get_csv, get_excel, get_html_tables, get_json

TSA = "https://www.tsa.gov/travel/passenger-volumes"
AAR_FEED = "https://www.aar.org/aar_news/weekly-rail-traffic-data/feed/"
POLA = "https://www.portoflosangeles.org/business/statistics/container-statistics/historical-teu-statistics-{}"
EDD_WARN = "https://edd.ca.gov/siteassets/files/jobs_and_training/warn/warn_report1.xlsx"
ERCOT = "https://www.ercot.com/api/1/services/read/dashboards"
CAISO = "https://www.caiso.com/outlook/current"
NWS = "https://api.weather.gov"
NASS = "https://quickstats.nass.usda.gov/api/api_GET/"


def _num(text) -> Optional[float]:
    try:
        v = float(str(text).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None
    return None if v != v else v  # NaN (an empty scraped cell) reads as missing


# --------------------------------------------------------------------------- #
# TSA checkpoint throughput
# --------------------------------------------------------------------------- #
def tsa_throughput(year: Optional[int] = None) -> pd.DataFrame:
    """Daily checkpoint travelers for one calendar year (current if omitted)."""
    url = TSA if year is None else "{}/{}".format(TSA, year)
    tables = get_html_tables(url, ttl=TTL_DAILY)
    for t in tables:
        cols = [str(c).lower() for c in t.columns]
        if any("date" in c for c in cols) and any("number" in c for c in cols):
            date_col = t.columns[[i for i, c in enumerate(cols) if "date" in c][0]]
            num_col = t.columns[[i for i, c in enumerate(cols) if "number" in c][0]]
            out = pd.DataFrame({
                "date": pd.to_datetime(t[date_col], errors="coerce"),
                "travelers": t[num_col].map(_num),
            }).dropna(subset=["date", "travelers"])
            if not out.empty:
                return out.sort_values("date").reset_index(drop=True)
    raise EmptyDataError("No TSA throughput table at {}".format(url))


# --------------------------------------------------------------------------- #
# AAR weekly rail traffic
# --------------------------------------------------------------------------- #
_RAIL_TOTAL = re.compile(
    r"total U\.S\. weekly rail traffic was ([\d,]+) carloads and intermodal units, (up|down) ([\d.]+) percent")
_RAIL_CARLOADS = re.compile(r"were ([\d,]+) carloads, (up|down) ([\d.]+) percent")
_RAIL_INTERMODAL = re.compile(
    r"intermodal volume was ([\d,]+) containers and trailers, (up|down) ([\d.]+) percent")
# "metallic ores and metals, up 2,449 carloads, to 24,801" — anchored to AAR's
# ten fixed commodity groups (longest first) so surrounding prose can't bleed
# into the name capture.
_RAIL_GROUPS = (
    "farm products excl\\. grain(?:, and food)?",
    "petroleum and petroleum products",
    "metallic ores and metals",
    "motor vehicles and parts",
    "miscellaneous carloads",
    "nonmetallic minerals",
    "forest products",
    "chemicals",
    "grain",
    "coal",
    "food",
)
_RAIL_MOVER = re.compile(
    r"\b(" + "|".join(_RAIL_GROUPS) + r"), (up|down) ([\d,]+) carloads, to ([\d,]+)")


def _signed(mag: str, direction: str) -> Optional[float]:
    v = _num(mag)
    return None if v is None else (-v if direction == "down" else v)


def rail_weekly() -> Tuple[pd.DataFrame, pd.DataFrame]:
    """The last ~10 AAR weekly releases parsed from their templated prose.

    Returns ``(weeks, movers)``: one row per release with the headline totals
    and year-over-year moves, and the latest week's named commodity-group
    movers. AAR names only the largest movers each week, not all 10 groups.
    """
    body = fetch(AAR_FEED, ttl=TTL_DAILY)
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise ProviderError("Could not parse the AAR feed: {}".format(exc))
    ns = {"content": "http://purl.org/rss/1.0/modules/content/"}
    weeks: List[dict] = []
    movers = pd.DataFrame()
    for item in root.iter("item"):
        title = (item.findtext("title") or "")
        stamp = re.search(r"Week Ending (\w+ \d+, \d{4})", title)
        html = item.findtext("content:encoded", namespaces=ns) or ""
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
        total = _RAIL_TOTAL.search(text)
        carloads = _RAIL_CARLOADS.search(text)
        intermodal = _RAIL_INTERMODAL.search(text)
        if not (stamp and total):
            continue
        weeks.append({
            "week_ending": pd.to_datetime(stamp.group(1)),
            "total_units": _num(total.group(1)),
            "total_yoy_pct": _signed(total.group(3), total.group(2)),
            "carloads": _num(carloads.group(1)) if carloads else None,
            "carloads_yoy_pct": _signed(carloads.group(3), carloads.group(2)) if carloads else None,
            "intermodal": _num(intermodal.group(1)) if intermodal else None,
            "intermodal_yoy_pct": _signed(intermodal.group(3), intermodal.group(2)) if intermodal else None,
        })
        if len(weeks) == 1:  # feed is newest-first; keep the latest week's movers
            movers = pd.DataFrame([
                {"group": m.group(1).strip(), "yoy_carloads": _signed(m.group(3), m.group(2)),
                 "carloads": _num(m.group(4))}
                for m in _RAIL_MOVER.finditer(text)
            ])
    if not weeks:
        raise EmptyDataError("No parsable weekly releases in the AAR feed")
    df = pd.DataFrame(weeks).sort_values("week_ending").reset_index(drop=True)
    return df, movers


# --------------------------------------------------------------------------- #
# Port of Los Angeles TEUs
# --------------------------------------------------------------------------- #
_MONTHS = ["January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December"]


def port_la_teu(year: int) -> pd.DataFrame:
    """Monthly container counts for one calendar year from the port's own table."""
    tables = get_html_tables(POLA.format(year), ttl=TTL_FUNDAMENTAL)
    rows = []
    for t in tables:
        grid = t.astype(str).values.tolist()
        for cells in grid:
            month = next((m for m in _MONTHS if cells and cells[0].strip() == m), None)
            if not month:
                continue
            nums = [_num(c) for c in cells[1:] if _num(c) is not None]
            # Loaded/empty/total imports, loaded/empty/total exports, total TEUs,
            # then the table's own prior-year change column.
            if len(nums) < 7:
                continue
            rows.append({
                "year": year,
                "month": month,
                "month_num": _MONTHS.index(month) + 1,
                "loaded_imports": nums[0],
                "loaded_exports": nums[3],
                "total_teus": nums[6],
                "yoy_pct": nums[7] if len(nums) > 7 else None,
            })
        if rows:
            break
    if not rows:
        raise EmptyDataError("No TEU table for {} at the Port of Los Angeles".format(year))
    return pd.DataFrame(rows).sort_values("month_num").reset_index(drop=True)


# --------------------------------------------------------------------------- #
# California WARN notices
# --------------------------------------------------------------------------- #
def warn_california() -> pd.DataFrame:
    """Every notice in the EDD's running fiscal-year WARN workbook."""
    sheets = get_excel(EDD_WARN, read_kwargs={"sheet_name": None, "header": None}, ttl=TTL_DAILY)
    name = next((n for n in sheets if "detail" in n.lower()), None)
    if name is None:
        raise ProviderError("The EDD workbook no longer carries a detailed WARN sheet")
    raw = sheets[name]
    header_at = next(
        (i for i in range(min(6, len(raw))) if "notice" in str(raw.iloc[i, 1]).lower()), None)
    if header_at is None:
        raise ProviderError("Unrecognised layout in the EDD WARN workbook")
    body = raw.iloc[header_at + 1:]
    df = pd.DataFrame({
        "notice_date": pd.to_datetime(body.iloc[:, 1], errors="coerce"),
        "effective_date": pd.to_datetime(body.iloc[:, 3], errors="coerce"),
        "company": body.iloc[:, 4].astype(str).str.strip(),
        "county": body.iloc[:, 0].astype(str).str.strip(),
        "type": body.iloc[:, 5].astype(str).str.strip(),
        "employees": body.iloc[:, 6].map(_num),
        "industry": body.iloc[:, 8].astype(str).str.strip() if raw.shape[1] > 8 else None,
    }).dropna(subset=["notice_date"])
    if df.empty:
        raise EmptyDataError("The EDD WARN workbook parsed to zero notices")
    df["notice_date"] = df["notice_date"].dt.strftime("%Y-%m-%d")
    df["effective_date"] = df["effective_date"].dt.strftime("%Y-%m-%d")
    return df.sort_values("notice_date", ascending=False).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Grid operators
# --------------------------------------------------------------------------- #
def ercot_load() -> pd.DataFrame:
    """Today's 5-minute demand, capacity and forecast from ERCOT's dashboard.

    The feed's ``forecast`` field is a 0/1 flag marking intervals that have
    not happened yet — their ``demand`` value *is* the forecast — so the flag
    splits one column into the actual and forecast series.
    """
    data = get_json("{}/supply-demand.json".format(ERCOT), ttl=TTL_QUOTE)
    rows = []
    for d in data.get("data") or []:
        value = d.get("demand") or None
        forecasted = bool(d.get("forecast"))
        rows.append({
            "time": str(d.get("timestamp", ""))[:16],
            "demand": None if forecasted else value,
            "forecast": value if forecasted else None,
            "capacity": d.get("capacity") or None,
        })
    rows = [r for r in rows if r["demand"] or r["forecast"]]
    if not rows:
        raise EmptyDataError("ERCOT returned an empty supply-demand series")
    return pd.DataFrame(rows)


def caiso_load() -> pd.DataFrame:
    """Today's 5-minute demand and day-ahead forecast from CAISO's outlook."""
    df = get_csv("{}/demand.csv".format(CAISO), ttl=TTL_QUOTE)
    if "Time" not in df.columns:
        raise ProviderError("Unrecognised CAISO demand file layout")
    cols = {c.lower(): c for c in df.columns}
    demand = cols.get("current demand")
    forecast = cols.get("day ahead forecast")
    out = pd.DataFrame({
        "time": df["Time"].astype(str),
        "demand": df[demand].map(_num) if demand else None,
        "capacity": None,
        "forecast": df[forecast].map(_num) if forecast else None,
    })
    out = out[out["demand"].notna() | out["forecast"].notna()]
    if out.empty:
        raise EmptyDataError("CAISO returned an empty demand file")
    return out.reset_index(drop=True)


def ercot_fuel_mix() -> pd.DataFrame:
    """The latest 5-minute generation by fuel on the ERCOT grid."""
    data = get_json("{}/fuel-mix.json".format(ERCOT), ttl=TTL_QUOTE)
    days = data.get("data") or {}
    if not days:
        raise EmptyDataError("ERCOT returned an empty fuel mix")
    latest_day = days[max(days)]
    stamp = max(latest_day)
    rows = [{"fuel": fuel, "mw": round(v.get("gen", 0.0), 1)}
            for fuel, v in latest_day[stamp].items()]
    df = pd.DataFrame(rows).sort_values("mw", ascending=False).reset_index(drop=True)
    df["as_of"] = stamp[:16]
    return df


def caiso_fuel_mix() -> pd.DataFrame:
    """The latest 5-minute generation by fuel on the CAISO grid."""
    raw = get_csv("{}/fuelsource.csv".format(CAISO), ttl=TTL_QUOTE)
    if "Time" not in raw.columns:
        raise ProviderError("Unrecognised CAISO fuel file layout")
    filled = raw.dropna(subset=[c for c in raw.columns if c != "Time"], how="all")
    if filled.empty:
        raise EmptyDataError("CAISO returned an empty fuel mix")
    last = filled.iloc[-1]
    rows = [{"fuel": c, "mw": _num(last[c])} for c in raw.columns if c != "Time"]
    df = pd.DataFrame([r for r in rows if r["mw"] is not None])
    df = df.sort_values("mw", ascending=False).reset_index(drop=True)
    df["as_of"] = str(last["Time"])
    return df


# --------------------------------------------------------------------------- #
# Weather and crops
# --------------------------------------------------------------------------- #
def weather_alerts(area: str = "TX") -> pd.DataFrame:
    """Active NWS alerts for one state/marine area code."""
    data = get_json(
        "{}/alerts/active".format(NWS),
        params={"area": area.strip().upper()},
        headers={"Accept": "application/geo+json"},
        ttl=TTL_QUOTE,
    )
    rows = []
    for f in data.get("features") or []:
        p = f.get("properties") or {}
        rows.append({
            "event": p.get("event"),
            "severity": p.get("severity"),
            "headline": p.get("headline"),
            "areas": (p.get("areaDesc") or "")[:120],
            "expires": str(p.get("expires") or "")[:16],
        })
    # No active alerts is a real, meaningful answer — return the empty frame.
    return pd.DataFrame(rows, columns=["event", "severity", "headline", "areas", "expires"])


def crop_progress(commodity: str = "CORN", year: Optional[int] = None) -> pd.DataFrame:
    """Weekly national crop-condition percentages from USDA NASS Quick Stats."""
    if not settings.nass_api_key:
        raise ProviderError(
            "USDA NASS wants a (free, instant) API key: request one at "
            "https://quickstats.nass.usda.gov/api and set MFT_NASS_API_KEY")
    year = year or pd.Timestamp("today").year
    data = get_json(NASS, params={
        "key": settings.nass_api_key,
        "source_desc": "SURVEY",
        "sector_desc": "CROPS",
        "commodity_desc": commodity.strip().upper(),
        "statisticcat_desc": "CONDITION",
        "agg_level_desc": "NATIONAL",
        "year": str(year),
        "format": "JSON",
    }, ttl=TTL_DAILY)
    if isinstance(data, dict) and data.get("error"):
        raise ProviderError("NASS refused the query: {}".format(data["error"]))
    rows = [
        {"week_ending": r.get("week_ending"),
         "measure": (r.get("unit_desc") or "").replace("PCT ", "% ").title(),
         "value": _num(r.get("Value"))}
        for r in (data.get("data") or [])
        if r.get("week_ending")
    ]
    if not rows:
        raise EmptyDataError("NASS has no {} {} condition rows".format(year, commodity))
    return pd.DataFrame(rows).sort_values(["week_ending", "measure"]).reset_index(drop=True)
