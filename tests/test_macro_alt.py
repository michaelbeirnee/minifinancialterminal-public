"""Deterministic tests for the macro half of the alt-data menu."""
from __future__ import annotations

import pandas as pd
import pytest

from backend.core.errors import EmptyDataError, ProviderError
from backend.core.registry import REGISTRY
from backend.extensions import altdata
from backend.providers import macro_alt


def test_macro_commands_registered():
    assert {"/altdata/nowcast/inflation", "/altdata/nowcast/gdp",
            "/altdata/nowcast/withheld_taxes", "/altdata/housing/redfin",
            "/altdata/housing/zillow", "/altdata/labor/job_postings",
            "/altdata/industry/steel", "/altdata/trade/comtrade"} <= set(REGISTRY)
    assert "entsoe" in REGISTRY["/altdata/grid/load"].providers


# --------------------------------------------------------------------------- #
# Cleveland Fed nowcast
# --------------------------------------------------------------------------- #
def test_cleveland_nowcast_parses_the_chart_feed(monkeypatch):
    node = [{
        "chart": {},
        "categories": [{"category": [{"label": "09/04"}, {"label": "09/05"}]}],
        "dataset": [
            {"seriesname": "CPI Inflation", "data": [{"value": "0.21"}, {"value": "0.23"}]},
            {"seriesname": "Core PCE Inflation", "data": [{"value": ""}, {"value": "0.12"}]},
        ],
    }]
    monkeypatch.setattr(macro_alt, "get_json", lambda url, **kw: node)
    result = altdata.nowcast_inflation()
    assert len(result.data) == 3  # the empty point is dropped
    assert result.extra["latest"] == {"CPI Inflation": 0.23, "Core PCE Inflation": 0.12}


# --------------------------------------------------------------------------- #
# GDPNow + withheld taxes
# --------------------------------------------------------------------------- #
def test_nowcast_gdp_reads_fred(monkeypatch):
    frame = pd.DataFrame(
        {"GDPNOW": [2.1, 2.4]},
        index=pd.Index(pd.to_datetime(["2026-08-01", "2026-09-01"]), name="date"))
    monkeypatch.setattr(altdata.fred, "series", lambda sid, **kw: frame)
    result = altdata.nowcast_gdp()
    assert result.extra == {"latest": 2.4, "as_of": "2026-09-01"}
    assert result.data["gdpnow"].tolist() == [2.1, 2.4]


def test_withheld_taxes_rolls_and_compares(monkeypatch):
    end = pd.Timestamp("today").normalize()
    dates = pd.date_range(end=end, periods=420)
    amounts = [20.0 if d > end - pd.Timedelta(days=28) else 10.0 for d in dates]
    frame = pd.DataFrame({"date": dates.strftime("%Y-%m-%d"), "amount": amounts})
    monkeypatch.setattr(altdata.macro_alt, "dts_withheld", lambda days=450: frame)
    result = altdata.nowcast_withheld()
    assert result.extra["latest_roll28"] == 560  # 28 days at 20
    assert result.extra["roll28_yoy_pct"] == 100.0  # against 28 days at 10
    # The partial-window head is trimmed.
    assert result.data["date"].iloc[0] >= str((dates[0] + pd.Timedelta(days=28)).date())


# --------------------------------------------------------------------------- #
# Housing
# --------------------------------------------------------------------------- #
def test_redfin_national_filters_and_renames(monkeypatch):
    frame = pd.DataFrame({
        "PERIOD_END": ["2026-08-01", "2026-08-01", "2026-08-08"],
        "PROPERTY_TYPE": ["All Residential", "Condo/Co-op", "All Residential"],
        "IS_SEASONALLY_ADJUSTED": [True, True, True],
        "MEDIAN_SALE_PRICE": [440000, 350000, 442000],
        "MEDIAN_SALE_PRICE_YOY": [0.031, 0.02, 0.033],
        "HOMES_SOLD_YOY": [-0.05, 0.0, -0.04],
        "INVENTORY_YOY": [0.12, 0.1, 0.11],
        "MEDIAN_DOM": [38, 40, 37],
    })
    monkeypatch.setattr(macro_alt, "get_csv", lambda url, **kw: frame.copy())
    df = macro_alt.redfin_national()
    assert df["date"].tolist() == ["2026-08-01", "2026-08-08"]  # condo row dropped
    assert df.iloc[-1]["median_sale_price"] == 442000


def test_zillow_series_melts_both_measures(monkeypatch):
    def fake_get_csv(url, **kw):
        return pd.DataFrame({
            "RegionID": [1], "SizeRank": [0], "RegionName": ["United States"],
            "RegionType": ["country"], "StateName": [None],
            "2026-07-31": [400000 if "zhvi" in url else 2000],
            "2026-08-31": [401000 if "zhvi" in url else 2010],
        })
    monkeypatch.setattr(macro_alt, "get_csv", fake_get_csv)
    df = macro_alt.zillow_series("united states")
    assert sorted(df["measure"].unique()) == ["ZHVI", "ZORI"]
    assert len(df) == 4
    zori = df[df["measure"] == "ZORI"]
    assert zori["value"].tolist() == [2000, 2010]


# --------------------------------------------------------------------------- #
# Hiring Lab
# --------------------------------------------------------------------------- #
def test_hiring_lab_aggregate_and_sector(monkeypatch):
    def fake_get_csv(url, **kw):
        if "aggregate" in url:
            return pd.DataFrame({
                "date": ["2026-09-01", "2026-09-01"], "jobcountry": ["US", "US"],
                "indeed_job_postings_index_SA": [97.7, 101.2],
                "indeed_job_postings_index_NSA": [99, 100],
                "variable": ["total postings", "new postings"],
            })
        return pd.DataFrame({
            "date": ["2026-09-01", "2026-09-01"], "jobcountry": ["US", "US"],
            "indeed_job_postings_index": [80.5, 120.0],
            "variable": ["total postings", "total postings"],
            "display_name": ["Software Development", "Nursing"],
        })
    monkeypatch.setattr(macro_alt, "get_csv", fake_get_csv)
    agg = macro_alt.hiring_lab()
    assert sorted(agg["series"].tolist()) == ["new postings", "total postings"]
    soft = macro_alt.hiring_lab("software")
    assert soft["series"].tolist() == ["Software Development"]
    assert soft["index"].iloc[0] == 80.5


# --------------------------------------------------------------------------- #
# AISI steel — the real paragraph, verbatim
# --------------------------------------------------------------------------- #
_AISI_TEXT = (
    "<p>In the week ending on August 29, 2026 , domestic raw steel production was "
    "1,818,000 net tons while the capability utilization rate was 78.7 percent. "
    "Production was 1,764,000 net tons in the week ending August 29, 2025, while "
    "the capability utilization then was 78.2 percent. The current week's "
    "production represents a 3.1 percent increase from the same period in the "
    "previous year. Production for the week ending August 29, 2026, is down 1.6 "
    "percent from the previous week ending August 22, 2026, when production was "
    "1,848,000 net tons and the rate of capability utilization was 80.0 percent. "
    "Adjusted year-to-date production through August 29, 2026, was 62,829,000 net "
    "tons, at a capability utilization rate of 79.0 percent. That is up 5.5 "
    "percent from the 59,540,000 net tons during the same period last year.</p>")


def test_aisi_steel_parses_the_weekly_paragraph(monkeypatch):
    monkeypatch.setattr(macro_alt, "get_text", lambda url, **kw: _AISI_TEXT)
    row = macro_alt.aisi_steel()
    assert row == {
        "week_ending": "2026-08-29", "tons": 1818000.0,
        "capability_utilization_pct": 78.7, "yoy_pct": 3.1, "wow_pct": -1.6,
        "ytd_tons": 62829000.0, "ytd_yoy_pct": 5.5,
    }


# --------------------------------------------------------------------------- #
# Comtrade
# --------------------------------------------------------------------------- #
def test_comtrade_walks_to_the_newest_filed_month(monkeypatch):
    calls = []

    def fake_get_json(url, params=None, **kw):
        if "partnerAreas" in url:
            return {"results": [{"id": "156", "text": "China"}, {"id": "842", "text": "USA"}]}
        calls.append(params["period"])
        if params.get("partnerCode") == 0:
            if len(calls) < 3:  # two empty months, then a filed one
                return {"data": []}
            return {"data": [{"partnerCode": 0, "primaryValue": 5.0e10}]}
        return {"data": [
            {"partnerCode": 0, "primaryValue": 5.0e10},
            {"partnerCode": 156, "primaryValue": 1.2e10},
            {"partnerCode": 842, "primaryValue": 0.9e10},
        ]}

    monkeypatch.setattr(macro_alt, "get_json", fake_get_json)
    period, world, partners = macro_alt.comtrade_latest(410)
    assert world == 5.0e10
    assert partners["partner"].tolist() == ["China", "USA"]  # world row excluded
    assert partners["share_pct"].tolist() == [24.0, 18.0]
    # The walk stepped backward month by month.
    assert calls[0] > calls[1] > calls[2]


# --------------------------------------------------------------------------- #
# ENTSO-E
# --------------------------------------------------------------------------- #
_ENTSOE_XML = """<?xml version="1.0"?>
<GL_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-6:generationloaddocument:3:0">
  <TimeSeries><Period>
    <timeInterval><start>2026-09-07T00:00Z</start><end>2026-09-07T02:00Z</end></timeInterval>
    <resolution>PT60M</resolution>
    <Point><position>1</position><quantity>52000</quantity></Point>
    <Point><position>2</position><quantity>51000</quantity></Point>
  </Period></TimeSeries>
</GL_MarketDocument>"""


def test_entsoe_requires_key_then_parses(monkeypatch):
    monkeypatch.setattr(macro_alt.settings, "entsoe_api_key", None)
    with pytest.raises(ProviderError, match="MFT_ENTSOE_API_KEY"):
        macro_alt.entsoe_load("DE")

    import xml.etree.ElementTree as ET
    monkeypatch.setattr(macro_alt.settings, "entsoe_api_key", "k")
    monkeypatch.setattr(macro_alt, "get_xml", lambda url, **kw: ET.fromstring(_ENTSOE_XML))
    df = macro_alt.entsoe_load("de")
    assert df["demand"].tolist() == [52000.0, 51000.0]
    assert df["time"].tolist() == ["2026-09-07 00:00", "2026-09-07 01:00"]

    with pytest.raises(ProviderError, match="Unknown zone"):
        macro_alt.entsoe_load("XX")


def test_grid_load_routes_to_entsoe(monkeypatch):
    frame = pd.DataFrame([{"time": "2026-09-07 00:00", "demand": 50000.0,
                           "forecast": None, "capacity": None}])
    seen = {}

    def fake_load(zone="DE", hours=48):
        seen["zone"] = zone
        return frame

    monkeypatch.setattr(altdata.macro_alt, "entsoe_load", fake_load)
    result = altdata.grid_load(zone="fr", provider="entsoe")
    assert seen["zone"] == "fr"
    assert result.extra == {"zone": "FR"}
