"""Deterministic tests for the political-money commands."""
from __future__ import annotations

import pandas as pd
import pytest

from backend.core.errors import EmptyDataError
from backend.core.registry import REGISTRY
from backend.extensions import altdata
from backend.providers import political


def test_political_commands_registered():
    assert {"/altdata/gov/awards", "/altdata/gov/spending_trend",
            "/altdata/gov/lobbying"} <= set(REGISTRY)


def test_usaspending_awards_posts_the_right_filters(monkeypatch):
    seen = {}

    def fake_get_json(url, method=None, json_body=None, **kw):
        seen.update(url=url, method=method, body=json_body)
        return {"results": [{
            "Award ID": "N0001926C1234", "Recipient Name": "LOCKHEED MARTIN CORP",
            "Start Date": "2026-08-15", "Award Amount": 250000000.0,
            "Awarding Agency": "Department of Defense",
            "Awarding Sub Agency": "Department of the Navy",
            "Description": "F-35 SUSTAINMENT " + "X" * 200,
        }]}

    monkeypatch.setattr(political, "get_json", fake_get_json)
    df = political.usaspending_awards("lockheed martin", months=6, limit=15)

    assert seen["method"] == "POST"
    assert seen["body"]["filters"]["recipient_search_text"] == ["lockheed martin"]
    assert seen["body"]["filters"]["award_type_codes"] == ["A", "B", "C", "D"]
    assert seen["body"]["sort"] == "Start Date"
    assert df.iloc[0]["amount"] == 250000000.0
    assert len(df.iloc[0]["description"]) == 140  # trimmed


def test_spending_trend_headline_skips_the_running_quarter(monkeypatch):
    today = pd.Timestamp("today")
    run_fy = today.year + 1 if today.month >= 10 else today.year
    run_q = (today.month - 10) % 12 // 3 + 1
    prev_fy, prev_q = (run_fy, run_q - 1) if run_q > 1 else (run_fy - 1, 4)
    frame = pd.DataFrame([
        {"period": "prior-year", "fiscal_year": prev_fy - 1, "quarter": prev_q, "obligations": 10e9},
        {"period": "complete", "fiscal_year": prev_fy, "quarter": prev_q, "obligations": 12e9},
        {"period": "running", "fiscal_year": run_fy, "quarter": run_q, "obligations": 1e9},
    ])
    monkeypatch.setattr(altdata.political, "usaspending_trend", lambda r, years=3: frame)
    result = altdata.gov_spending_trend(recipient="lockheed martin")
    # The partial running quarter is charted but never the headline.
    assert result.extra["latest_period"] == "complete"
    assert result.extra["yoy_pct"] == 20.0
    assert result.extra["running_partial"] is True
    assert len(result.data) == 3


def test_trend_provider_sorts_fiscal_quarters(monkeypatch):
    payload = {"results": [
        {"time_period": {"fiscal_year": "2026", "quarter": "1"}, "aggregated_amount": 2.0},
        {"time_period": {"fiscal_year": "2025", "quarter": "4"}, "aggregated_amount": 1.0},
        {"time_period": {}, "aggregated_amount": 9.0},  # malformed rows are skipped
    ]}
    monkeypatch.setattr(political, "get_json", lambda *a, **kw: payload)
    df = political.usaspending_trend("x")
    assert df["period"].tolist() == ["FY25Q4", "FY26Q1"]


def test_lobbying_merges_income_and_expenses(monkeypatch):
    payload = {"count": 3, "results": [
        {"filing_period_display": "1st Quarter (Jan 1 - Mar 31)",
         "filing_type_display": "1st Quarter - Report", "income": "80000.00",
         "expenses": None, "dt_posted": "2026-04-20T10:00:00",
         "client": {"name": "NVIDIA"}, "registrant": {"name": "Outside Firm LLC"}},
        {"filing_period_display": "1st Quarter (Jan 1 - Mar 31)",
         "filing_type_display": "1st Quarter - Report", "income": None,
         "expenses": "500000.00", "dt_posted": "2026-04-18T09:00:00",
         "client": {"name": "NVIDIA"}, "registrant": {"name": "NVIDIA Corp"}},
        {"filing_period_display": "2nd Quarter (Apr 1 - Jun 30)",
         "filing_type_display": "2nd Quarter - Termination", "income": None,
         "expenses": None, "dt_posted": None,
         "client": {"name": "NVIDIA"}, "registrant": {"name": "Gone LLC"}},
    ]}
    monkeypatch.setattr(political, "get_json", lambda *a, **kw: payload)
    result = altdata.gov_lobbying(client="nvidia")
    assert result.extra["filings"] == 3
    assert result.extra["reported_total"] == 580000
    amounts = result.data["amount"].tolist()
    assert amounts[0] == 80000.0 and amounts[1] == 500000.0 and pd.isna(amounts[2])


def test_lobbying_empty_year_raises(monkeypatch):
    monkeypatch.setattr(political, "get_json", lambda *a, **kw: {"count": 0, "results": []})
    with pytest.raises(EmptyDataError):
        political.lobbying_filings("nosuchco", 2026)
