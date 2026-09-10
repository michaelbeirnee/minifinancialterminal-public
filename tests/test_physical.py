"""Deterministic tests for the physical-economy nowcasts on the alt-data menu."""
from __future__ import annotations

import pandas as pd
import pytest

from backend.core.errors import ProviderError
from backend.core.registry import REGISTRY
from backend.extensions import altdata
from backend.providers import physical


def test_physical_commands_registered():
    assert {"/altdata/travel/tsa", "/altdata/rail/weekly", "/altdata/ports/la_teu",
            "/altdata/warn/notices", "/altdata/grid/load", "/altdata/grid/fuel_mix",
            "/altdata/weather/alerts", "/altdata/crops/progress"} <= set(REGISTRY)


# --------------------------------------------------------------------------- #
# AAR weekly rail
# --------------------------------------------------------------------------- #
_AAR_BODY = (
    "For this week, total U.S. weekly rail traffic was 543,212 carloads and intermodal "
    "units, up 4.1 percent compared with the same week last year. Total carloads for the "
    "week ending August 29 were 240,021 carloads, up 2.2 percent compared with the same "
    "week in 2025, while U.S. weekly intermodal volume was 303,191 containers and "
    "trailers, up 5.7 percent compared to 2025. They included metallic ores and metals, "
    "up 2,449 carloads, to 24,801; grain, up 1,644 carloads, to 21,359. Commodity groups "
    "that posted decreases were chemicals, down 1,322 carloads, to 33,640."
)

_AAR_FEED = """<?xml version="1.0"?>
<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<item>
  <title>AAR Reports Weekly Rail Traffic for the Week Ending August 29, 2026</title>
  <content:encoded><![CDATA[<p>{}</p>]]></content:encoded>
</item>
<item>
  <title>AAR Reports Weekly Rail Traffic for the Week Ending August 22, 2026</title>
  <content:encoded><![CDATA[<p>For this week, total U.S. weekly rail traffic was
  500,000 carloads and intermodal units, down 1.0 percent compared with the same week
  last year.</p>]]></content:encoded>
</item>
</channel></rss>""".format(_AAR_BODY)


def test_rail_weekly_parses_the_templated_prose(monkeypatch):
    monkeypatch.setattr(physical, "fetch", lambda url, **kw: _AAR_FEED.encode())
    weeks, movers = physical.rail_weekly()

    assert len(weeks) == 2  # sorted oldest-first
    latest = weeks.iloc[-1]
    assert latest["week_ending"] == pd.Timestamp("2026-08-29")
    assert latest["total_units"] == 543212 and latest["total_yoy_pct"] == 4.1
    assert latest["carloads"] == 240021 and latest["carloads_yoy_pct"] == 2.2
    assert latest["intermodal"] == 303191 and latest["intermodal_yoy_pct"] == 5.7
    assert weeks.iloc[0]["total_yoy_pct"] == -1.0

    assert movers["group"].tolist() == ["metallic ores and metals", "grain", "chemicals"]
    assert movers["yoy_carloads"].tolist() == [2449, 1644, -1322]
    assert movers["carloads"].tolist() == [24801, 21359, 33640]


# --------------------------------------------------------------------------- #
# TSA
# --------------------------------------------------------------------------- #
def test_tsa_throughput_shapes_the_table(monkeypatch):
    frame = pd.DataFrame({"Date": ["9/6/2026", "9/5/2026", "junk"],
                          "Numbers": ["2,741,065", "2,542,110", None]})
    monkeypatch.setattr(physical, "get_html_tables", lambda url, **kw: [frame])
    df = physical.tsa_throughput()
    assert df["date"].tolist() == [pd.Timestamp("2026-09-05"), pd.Timestamp("2026-09-06")]
    assert df["travelers"].tolist() == [2542110.0, 2741065.0]


def test_tsa_command_matches_same_weekday_year_ago(monkeypatch):
    year = pd.Timestamp("today").year
    cur_dates = pd.date_range("{}-09-01".format(year), periods=7)

    def fake_tsa(y=None):
        if y is None:
            return pd.DataFrame({"date": cur_dates, "travelers": [100.0] * 7})
        return pd.DataFrame({"date": cur_dates - pd.Timedelta(days=364),
                             "travelers": [80.0] * 7})

    monkeypatch.setattr(altdata.physical, "tsa_throughput", fake_tsa)
    result = altdata.tsa_throughput()

    assert result.extra["avg7"] == 100
    assert result.extra["avg7_yoy_pct"] == 25.0
    assert result.extra["latest_travelers"] == 100
    yoy = [r for r in result.data.to_dict("records") if pd.notna(r["yoy_pct"])]
    assert len(yoy) == 7 and all(round(r["yoy_pct"]) == 25 for r in yoy)


# --------------------------------------------------------------------------- #
# Port of LA
# --------------------------------------------------------------------------- #
def test_port_la_teu_reads_month_rows(monkeypatch):
    grid = pd.DataFrame([
        ["Imports", "Loaded", "Empty", "Total", "Loaded", "Empty", "Total", "Total", "Change"],
        ["January", "421,593.75", "115.00", "421,708.75", "104,297.00",
         "285,994.50", "390,291.50", "812,000.25", "-12.14%"],
        ["Total", "1", "2", "3", "4", "5", "6", "7", "8"],
    ])
    monkeypatch.setattr(physical, "get_html_tables", lambda url, **kw: [grid])
    df = physical.port_la_teu(2026)

    assert len(df) == 1  # the "Total" row is not a month
    row = df.iloc[0]
    assert row["month"] == "January" and row["month_num"] == 1 and row["year"] == 2026
    assert row["loaded_imports"] == 421593.75
    assert row["loaded_exports"] == 104297.0
    assert row["total_teus"] == 812000.25
    assert row["yoy_pct"] == -12.14


# --------------------------------------------------------------------------- #
# WARN
# --------------------------------------------------------------------------- #
def _warn_workbook():
    rows = [
        ["WARN REPORT - 07/01/2026", None, None, None, None, None, None, None, None],
        ["County/Parish", "Notice\nDate", "Processed\nDate", "Effective \nDate",
         "Company", "Layoff/\nClosure", "No. Of\nEmployees", "Address", "Related Industry"],
        ["Los Angeles County", "2026-08-30", "2026-09-01", "2026-10-30",
         "Acme Corp", "Layoff Permanent", 250, "1 Main St", "51 Information"],
        ["Sacramento County", "2026-06-15", "2026-06-16", "2026-08-15",
         "Widgets Inc", "Closure Permanent", 40, "2 Oak Ave", "31-33 Manufacturing"],
    ]
    return {"Index": pd.DataFrame([["x"]]), "Detailed WARN Report ": pd.DataFrame(rows)}


def test_warn_california_parses_the_detail_sheet(monkeypatch):
    monkeypatch.setattr(physical, "get_excel", lambda url, **kw: _warn_workbook())
    df = physical.warn_california()
    assert df["company"].tolist() == ["Acme Corp", "Widgets Inc"]  # newest first
    assert df.iloc[0]["notice_date"] == "2026-08-30"
    assert df.iloc[0]["employees"] == 250
    assert df.iloc[1]["type"] == "Closure Permanent"


def test_warn_command_windows(monkeypatch):
    today = pd.Timestamp("today")
    frame = pd.DataFrame([
        {"notice_date": str((today - pd.Timedelta(days=5)).date()), "effective_date": None,
         "company": "A", "county": "X", "type": "Layoff", "employees": 100, "industry": None},
        {"notice_date": str((today - pd.Timedelta(days=60)).date()), "effective_date": None,
         "company": "B", "county": "Y", "type": "Layoff", "employees": 50, "industry": None},
        {"notice_date": str((today - pd.Timedelta(days=200)).date()), "effective_date": None,
         "company": "C", "county": "Z", "type": "Closure", "employees": 25, "industry": None},
    ])
    monkeypatch.setattr(altdata.physical, "warn_california", lambda: frame)
    result = altdata.warn_notices(limit=2)
    assert result.extra == {"notices_30d": 1, "workers_30d": 100,
                            "notices_90d": 2, "workers_90d": 150, "total_in_file": 3}
    assert len(result.data) == 2


# --------------------------------------------------------------------------- #
# Grids
# --------------------------------------------------------------------------- #
def test_ercot_load_splits_actuals_from_flagged_forecasts(monkeypatch):
    payload = {"data": [
        {"timestamp": "2026-09-07 00:00:00-0500", "demand": 64776, "capacity": 85152, "forecast": 0},
        {"timestamp": "2026-09-07 23:55:00-0500", "demand": 71000, "capacity": 94000, "forecast": 1},
        {"timestamp": "2026-09-07 23:59:00-0500", "demand": 0, "capacity": 0, "forecast": 0},
    ]}
    monkeypatch.setattr(physical, "get_json", lambda url, **kw: payload)
    df = physical.ercot_load()
    assert len(df) == 2  # the all-zero interval is dropped
    assert df.iloc[0]["demand"] == 64776 and pd.isna(df.iloc[0]["forecast"])
    assert df.iloc[1]["forecast"] == 71000 and pd.isna(df.iloc[1]["demand"])


def test_caiso_load_normalises_columns(monkeypatch):
    frame = pd.DataFrame({
        "Time": ["00:00", "00:05", "23:55"],
        "Day ahead forecast": [26669, 25597, 27000],
        "Hour ahead forecast": [25464, 25464, None],
        "Current demand": [25498, None, None],
        "Demand response": [None, None, None],
    })
    monkeypatch.setattr(physical, "get_csv", lambda url, **kw: frame)
    df = physical.caiso_load()
    assert df.iloc[0]["demand"] == 25498 and df.iloc[0]["forecast"] == 26669
    assert len(df) == 3  # forecast-only rows survive


def test_fuel_mix_command_adds_shares(monkeypatch):
    frame = pd.DataFrame([
        {"fuel": "Natural Gas", "mw": 60.0, "as_of": "2026-09-07 12:15"},
        {"fuel": "Wind", "mw": 40.0, "as_of": "2026-09-07 12:15"},
        {"fuel": "Power Storage", "mw": -10.0, "as_of": "2026-09-07 12:15"},
    ])
    monkeypatch.setattr(altdata.physical, "ercot_fuel_mix", lambda: frame.copy())
    result = altdata.grid_fuel_mix(provider="ercot")
    shares = {r["fuel"]: r["share_pct"] for r in result.data.to_dict("records")}
    assert shares == {"Natural Gas": 60.0, "Wind": 40.0, "Power Storage": 0.0}
    assert result.extra["total_mw"] == 100


def test_ercot_fuel_mix_takes_latest_stamp(monkeypatch):
    payload = {"data": {
        "2026-09-06": {"2026-09-06 23:55:00-0500": {"Solar": {"gen": 1.0}}},
        "2026-09-07": {
            "2026-09-07 00:00:00-0500": {"Solar": {"gen": 2.0}},
            "2026-09-07 12:15:00-0500": {"Solar": {"gen": 3.0}, "Nuclear": {"gen": 5.0}},
        },
    }}
    monkeypatch.setattr(physical, "get_json", lambda url, **kw: payload)
    df = physical.ercot_fuel_mix()
    assert df["fuel"].tolist() == ["Nuclear", "Solar"]  # sorted by MW
    assert df["mw"].tolist() == [5.0, 3.0]
    assert df["as_of"].iloc[0].startswith("2026-09-07 12:15")


# --------------------------------------------------------------------------- #
# Weather & crops
# --------------------------------------------------------------------------- #
def test_weather_alerts_and_the_zero_case(monkeypatch):
    payload = {"features": [{"properties": {
        "event": "Heat Advisory", "severity": "Moderate",
        "headline": "Heat Advisory until 7 PM", "areaDesc": "Bexar; Travis",
        "expires": "2026-09-07T19:00:00-05:00"}}]}
    monkeypatch.setattr(physical, "get_json", lambda url, **kw: payload)
    result = altdata.weather_alerts(area="tx")
    assert result.extra == {"area": "TX", "active": 1}
    assert result.data.iloc[0]["event"] == "Heat Advisory"

    monkeypatch.setattr(physical, "get_json", lambda url, **kw: {"features": []})
    result = altdata.weather_alerts(area="RI")
    assert result.extra["active"] == 0 and len(result.data) == 0


def test_crop_progress_requires_the_free_key(monkeypatch):
    monkeypatch.setattr(physical.settings, "nass_api_key", None)
    with pytest.raises(ProviderError, match="MFT_NASS_API_KEY"):
        physical.crop_progress("CORN")


def test_crop_progress_shapes_rows(monkeypatch):
    monkeypatch.setattr(physical.settings, "nass_api_key", "k")
    payload = {"data": [
        {"week_ending": "2026-08-30", "unit_desc": "PCT EXCELLENT", "Value": "18"},
        {"week_ending": "2026-08-30", "unit_desc": "PCT GOOD", "Value": "49"},
        {"week_ending": "2026-08-23", "unit_desc": "PCT GOOD", "Value": "51"},
        {"week_ending": None, "unit_desc": "PCT GOOD", "Value": "1"},
    ]}
    monkeypatch.setattr(physical, "get_json", lambda url, **kw: payload)
    df = physical.crop_progress("corn")
    assert len(df) == 3  # the week-less row is dropped
    assert df.iloc[-1]["measure"] == "% Good" and df.iloc[-1]["value"] == 49
    assert df.iloc[0]["week_ending"] == "2026-08-23"
