"""Macro alternative-data providers: nowcasts, housing, postings, steel, trade, EU load.

The macro half of the alt-data layer, from free primary sources:

* Cleveland Fed daily inflation nowcasts (the chart's own JSON feed)
* Daily Treasury Statement withheld income/FICA taxes (FiscalData API) —
  labor income in near-real time
* Redfin's national weekly-updated market tracker and Zillow's ZHVI/ZORI
  research CSVs — housing as data rather than as news
* Indeed Hiring Lab's job-postings index (their public GitHub CSVs)
* AISI weekly raw steel production (templated text on steel.org)
* UN Comtrade's keyless public preview (real reporting lag — the provider
  walks back to the newest month a reporter has filed)
* ENTSO-E transparency platform for EU grid load — the one source here
  wanting a (free) registered key: ``MFT_ENTSOE_API_KEY``

Probed but deliberately absent: the Kiel Trade Indicator (discontinued —
the institute's rebranded site 404s it), Korea's 20-day customs flash (the
English press board is a JS shell; the Korean board scrape is too brittle)
and layoffs.fyi (an Airtable embed with an unstable handshake).
"""
from __future__ import annotations

import re
from typing import Dict, Optional, Tuple

import pandas as pd

from ..config import settings
from ..core.caching import TTL_DAILY, TTL_INTRADAY, TTL_REFERENCE
from ..core.errors import EmptyDataError, ProviderError
from ..core.http import get_csv, get_json, get_text, get_xml, strip_ns

CLEVELAND = "https://www.clevelandfed.org/-/media/files/webcharts/inflationnowcasting/nowcast_{}.json"
DTS = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service"
       "/v1/accounting/dts/deposits_withdrawals_operating_cash")
REDFIN = ("https://redfin-public-data.s3.us-west-2.amazonaws.com"
          "/redfin_market_tracker/us_national_market_tracker.tsv000.gz")
ZILLOW = {
    "zhvi": "https://files.zillowstatic.com/research/public_csvs/zhvi/"
            "Metro_zhvi_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv",
    "zori": "https://files.zillowstatic.com/research/public_csvs/zori/"
            "Metro_zori_uc_sfrcondomfr_sm_month.csv",
}
HIRING_LAB = "https://raw.githubusercontent.com/hiring-lab/job_postings_tracker/master/US/{}"
AISI = "https://www.steel.org/industry-data/"
COMTRADE = "https://comtradeapi.un.org/public/v1/preview/C/M/HS"
COMTRADE_PARTNERS = "https://comtradeapi.un.org/files/v1/app/reference/partnerAreas.json"
ENTSOE = "https://web-api.tp.entsoe.eu/api"


def _num(text) -> Optional[float]:
    try:
        v = float(str(text).replace(",", "").replace("%", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None
    return None if v != v else v


# --------------------------------------------------------------------------- #
# Cleveland Fed inflation nowcast
# --------------------------------------------------------------------------- #
def cleveland_nowcast(view: str = "month") -> pd.DataFrame:
    """The nowcast chart's own JSON: one row per (label, series) with a value.

    Series are CPI / Core CPI / PCE / Core PCE nowcasts plus "Actual ..."
    once a print lands; labels are the chart's own x-axis (dates and month
    markers), kept verbatim.
    """
    if view not in ("month", "quarter", "year"):
        raise ProviderError("view must be month, quarter or year")
    data = get_json(CLEVELAND.format(view), params={"sc_lang": "en"}, ttl=TTL_INTRADAY)
    node = data[0] if isinstance(data, list) and data else data
    labels = [c.get("label") for c in
              ((node.get("categories") or [{}])[0].get("category") or [])]
    rows = []
    for ds in node.get("dataset") or []:
        name = ds.get("seriesname")
        for label, point in zip(labels, ds.get("data") or []):
            value = _num((point or {}).get("value"))
            if value is not None:
                rows.append({"label": label, "series": name, "value": value})
    if not rows:
        raise EmptyDataError("The Cleveland Fed nowcast feed parsed to zero points")
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# Daily Treasury Statement — withheld taxes
# --------------------------------------------------------------------------- #
def dts_withheld(days: int = 450) -> pd.DataFrame:
    """Daily withheld individual income/FICA tax deposits, in $ millions."""
    start = (pd.Timestamp("today") - pd.Timedelta(days=days)).strftime("%Y-%m-%d")
    data = get_json(DTS, params={
        "filter": "transaction_catg:eq:Taxes - Withheld Individual/FICA,"
                  "record_date:gte:{}".format(start),
        "fields": "record_date,transaction_today_amt",
        "page[size]": 10000,
        "sort": "record_date",
    }, ttl=TTL_INTRADAY)
    rows = [
        {"date": r.get("record_date"), "amount": _num(r.get("transaction_today_amt"))}
        for r in data.get("data") or []
    ]
    rows = [r for r in rows if r["date"] and r["amount"] is not None]
    if not rows:
        raise EmptyDataError("FiscalData returned no withheld-tax rows")
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# Housing
# --------------------------------------------------------------------------- #
def redfin_national() -> pd.DataFrame:
    """Redfin's national market tracker: seasonally adjusted 30-day windows."""
    df = get_csv(REDFIN, read_kwargs={"sep": "\t", "compression": "gzip"}, ttl=TTL_DAILY)
    df.columns = [str(c).strip('"').lower() for c in df.columns]
    sub = df[(df.get("property_type") == "All Residential")
             & (df.get("is_seasonally_adjusted") == True)]  # noqa: E712 - pandas mask
    if sub.empty:
        raise EmptyDataError("No seasonally adjusted All-Residential rows in the Redfin file")
    keep = ["period_end", "median_sale_price", "median_sale_price_yoy", "homes_sold_yoy",
            "inventory_yoy", "median_dom", "avg_sale_to_list", "months_of_supply"]
    out = sub[[c for c in keep if c in sub.columns]].copy()
    out = out.rename(columns={"period_end": "date"}).sort_values("date")
    return out.reset_index(drop=True)


def zillow_series(region: str = "United States") -> pd.DataFrame:
    """ZHVI (home values) and ZORI (asking rents) for one region, long-form.

    ``region`` matches Zillow's metro names ("Austin, TX") or the national row.
    """
    frames = []
    for measure, url in ZILLOW.items():
        wide = get_csv(url, ttl=TTL_DAILY)
        match = wide[wide["RegionName"].str.lower() == region.strip().lower()]
        if match.empty:
            match = wide[wide["RegionName"].str.lower().str.contains(
                region.strip().lower(), na=False)]
        if match.empty:
            continue
        row = match.iloc[0]
        for col in wide.columns:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(col)) and _num(row[col]) is not None:
                frames.append({"date": col, "measure": measure.upper(),
                               "region": row["RegionName"], "value": _num(row[col])})
    if not frames:
        raise EmptyDataError("Zillow has no region matching {!r}".format(region))
    return pd.DataFrame(frames).sort_values(["date", "measure"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Indeed Hiring Lab job postings
# --------------------------------------------------------------------------- #
def hiring_lab(sector: Optional[str] = None) -> pd.DataFrame:
    """Indeed's US job-postings index (Feb 1 2020 = 100), daily.

    Without ``sector``: the aggregate file's seasonally adjusted total and
    new-postings series. With one: the (larger) sector file filtered to
    display names containing it.
    """
    if not sector:
        df = get_csv(HIRING_LAB.format("aggregate_job_postings_US.csv"), ttl=TTL_DAILY)
        out = pd.DataFrame({
            "date": df["date"],
            "series": df["variable"],
            "index": df["indeed_job_postings_index_SA"].map(_num),
        })
    else:
        df = get_csv(HIRING_LAB.format("job_postings_by_sector_US.csv"), ttl=TTL_DAILY)
        df = df[df["display_name"].str.lower().str.contains(sector.strip().lower(), na=False)]
        out = pd.DataFrame({
            "date": df["date"],
            "series": df["display_name"],
            "index": df["indeed_job_postings_index"].map(_num),
        })
    out = out.dropna(subset=["index"])
    if out.empty:
        raise EmptyDataError("No Hiring Lab series matching {!r}".format(sector))
    return out.sort_values(["date", "series"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# AISI weekly raw steel
# --------------------------------------------------------------------------- #
_STEEL_WEEK = re.compile(
    r"In the week ending on (\w+ \d+, \d{4})\s*, domestic raw steel production was "
    r"([\d,]+) net tons while the capability utilization rate was ([\d.]+) percent")
_STEEL_YOY = re.compile(r"represents a ([\d.]+) percent (increase|decrease) from the same period")
_STEEL_WOW = re.compile(r"is (down|up) ([\d.]+) percent from the previous week")
_STEEL_YTD = re.compile(
    r"Adjusted year-to-date production.*?was ([\d,]+) net tons, at a capability "
    r"utilization rate of ([\d.]+) percent\. That is (up|down) ([\d.]+) percent")


def aisi_steel() -> dict:
    """The latest weekly raw-steel paragraph from steel.org, parsed."""
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", get_text(AISI, ttl=TTL_INTRADAY)))
    text = text.replace("&#8217;", "'").replace("’", "'")
    week = _STEEL_WEEK.search(text)
    if not week:
        raise EmptyDataError("No weekly production sentence on the AISI page — layout changed?")
    yoy = _STEEL_YOY.search(text)
    wow = _STEEL_WOW.search(text)
    ytd = _STEEL_YTD.search(text)
    sign = {"increase": 1, "up": 1, "decrease": -1, "down": -1}
    return {
        "week_ending": str(pd.to_datetime(week.group(1)).date()),
        "tons": _num(week.group(2)),
        "capability_utilization_pct": _num(week.group(3)),
        "yoy_pct": sign[yoy.group(2)] * _num(yoy.group(1)) if yoy else None,
        "wow_pct": sign[wow.group(1)] * _num(wow.group(2)) if wow else None,
        "ytd_tons": _num(ytd.group(1)) if ytd else None,
        "ytd_yoy_pct": sign[ytd.group(3)] * _num(ytd.group(4)) if ytd else None,
    }


# --------------------------------------------------------------------------- #
# UN Comtrade (public preview, keyless, lagged)
# --------------------------------------------------------------------------- #
REPORTERS: Dict[str, int] = {
    "korea": 410, "china": 156, "germany": 276, "japan": 392,
    "vietnam": 704, "usa": 842, "india": 699, "mexico": 484, "brazil": 76,
}


def _comtrade(params: dict) -> list:
    data = get_json(COMTRADE, params=params, ttl=TTL_DAILY)
    if data.get("error"):
        raise ProviderError("Comtrade refused the query: {}".format(data["error"]))
    return data.get("data") or []


def comtrade_latest(reporter: int, flow: str = "X",
                    max_walk: int = 10) -> Tuple[str, float, pd.DataFrame]:
    """The newest month ``reporter`` has filed, with its top partner split.

    Reporters file to the UN months late, so the walk starts three months
    back and steps until a period answers. Returns ``(period, world_total,
    partners)`` with values in US dollars.
    """
    probe = pd.Timestamp("today").replace(day=1) - pd.DateOffset(months=3)
    period, world = None, None
    for _ in range(max_walk):
        rows = _comtrade({"reporterCode": reporter, "period": probe.strftime("%Y%m"),
                          "cmdCode": "TOTAL", "flowCode": flow, "partnerCode": 0})
        if rows:
            period = probe.strftime("%Y%m")
            world = _num(rows[0].get("primaryValue"))
            break
        probe -= pd.DateOffset(months=1)
    if period is None:
        raise EmptyDataError("No filed month found in the last {} tried".format(max_walk))
    names = {}
    try:
        ref = get_json(COMTRADE_PARTNERS, ttl=TTL_REFERENCE)
        names = {int(r["id"]): r.get("text") for r in ref.get("results") or [] if r.get("id")}
    except (ProviderError, ValueError, TypeError):
        pass  # codes still render without pretty names
    partners = []
    for r in _comtrade({"reporterCode": reporter, "period": period,
                        "cmdCode": "TOTAL", "flowCode": flow}):
        code = r.get("partnerCode")
        if code in (0, None):  # the world row duplicates the total
            continue
        partners.append({"partner": names.get(code) or str(code),
                         "value": _num(r.get("primaryValue"))})
    df = pd.DataFrame(partners).dropna(subset=["value"])
    df = df.sort_values("value", ascending=False).head(15).reset_index(drop=True)
    if world:
        df["share_pct"] = (df["value"] / world * 100).round(1)
    return period, world, df


# --------------------------------------------------------------------------- #
# ENTSO-E — EU grid load (free registered key)
# --------------------------------------------------------------------------- #
ENTSOE_ZONES = {
    "DE": "10Y1001A1001A82H", "FR": "10YFR-RTE------C", "ES": "10YES-REE------0",
    "IT": "10YIT-GRTN-----B", "NL": "10YNL----------L", "PL": "10YPL-AREA-----S",
}


def entsoe_load(zone: str = "DE", hours: int = 48) -> pd.DataFrame:
    """Actual total load for one EU bidding zone, matching the grid/load shape."""
    if not settings.entsoe_api_key:
        raise ProviderError(
            "ENTSO-E wants a (free) API key: register at transparency.entsoe.eu, "
            "request API access and set MFT_ENTSOE_API_KEY")
    code = ENTSOE_ZONES.get(zone.strip().upper())
    if not code:
        raise ProviderError("Unknown zone {!r}. Available: {}".format(
            zone, ", ".join(sorted(ENTSOE_ZONES))))
    end = pd.Timestamp.utcnow().floor("h")
    start = end - pd.Timedelta(hours=hours)
    root = get_xml(ENTSOE, params={
        "securityToken": settings.entsoe_api_key,
        "documentType": "A65", "processType": "A16",
        "outBiddingZone_Domain": code,
        "periodStart": start.strftime("%Y%m%d%H%M"),
        "periodEnd": end.strftime("%Y%m%d%H%M"),
    }, ttl=TTL_INTRADAY)
    rows = []
    for series in root.iter():
        if strip_ns(series.tag) != "TimeSeries":
            continue
        for period in series.iter():
            if strip_ns(period.tag) != "Period":
                continue
            begin, step = None, None
            for child in period:
                tag = strip_ns(child.tag)
                if tag == "timeInterval":
                    for t in child:
                        if strip_ns(t.tag) == "start":
                            begin = pd.Timestamp(t.text)
                elif tag == "resolution":
                    step = pd.Timedelta(child.text.replace("PT", "").replace("M", "min"))
                elif tag == "Point" and begin is not None and step is not None:
                    pos, qty = None, None
                    for p in child:
                        if strip_ns(p.tag) == "position":
                            pos = int(p.text)
                        elif strip_ns(p.tag) == "quantity":
                            qty = _num(p.text)
                    if pos and qty is not None:
                        stamp = begin + step * (pos - 1)
                        rows.append({"time": stamp.strftime("%Y-%m-%d %H:%M"),
                                     "demand": qty, "forecast": None, "capacity": None})
    if not rows:
        raise EmptyDataError("ENTSO-E returned no load points for {}".format(zone))
    return pd.DataFrame(rows).sort_values("time").reset_index(drop=True)
