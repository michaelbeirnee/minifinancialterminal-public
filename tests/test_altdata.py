"""Deterministic tests for the alt-data menu: wiki attention, trends, job boards."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from backend.core.errors import EmptyDataError, ProviderError
from backend.core.registry import REGISTRY
from backend.extensions import altdata
from backend.providers import attention


def test_altdata_commands_registered():
    assert {"/altdata/wiki/views", "/altdata/wiki/search",
            "/altdata/trends/interest", "/altdata/jobs/board"} <= set(REGISTRY)


def test_altdata_sheet_served(client):
    res = client.get("/altdata")
    assert res.status_code == 200
    assert "ALT DATA" in res.text
    # _serve_page stamps assets with their mtime so caches can't go stale.
    assert "/static/altdata.js?v=" in res.text


# --------------------------------------------------------------------------- #
# Wikipedia
# --------------------------------------------------------------------------- #
def test_wiki_views_splits_on_pipe_and_warns(monkeypatch):
    calls = []

    def fake_views(page, start, end, project="en.wikipedia"):
        calls.append((page, start, end))
        if page == "Bogus":
            raise EmptyDataError("no data")
        return pd.DataFrame([{"date": pd.Timestamp("2026-09-01"), "page": page, "views": 100}])

    monkeypatch.setattr(altdata.attention, "wiki_pageviews", fake_views)
    result = altdata.wiki_views(pages="Nvidia | Tesla, Inc. | Bogus",
                                start_date="2026-06-01", end_date="2026-09-01")

    # Pipe separation keeps the comma inside "Tesla, Inc." intact.
    assert [c[0] for c in calls] == ["Nvidia", "Tesla, Inc.", "Bogus"]
    assert calls[0][1:] == ("20260601", "20260901")
    assert sorted(set(result.data["page"])) == ["Nvidia", "Tesla, Inc."]
    assert result.warnings and "Bogus" in result.warnings[0]


def test_wiki_views_raises_when_every_title_fails(monkeypatch):
    def fail(page, start, end, project="en.wikipedia"):
        raise ProviderError("HTTP 404")

    monkeypatch.setattr(altdata.attention, "wiki_pageviews", fail)
    with pytest.raises(EmptyDataError):
        altdata.wiki_views(pages="Nvidia")


def test_wiki_pageviews_encodes_title(monkeypatch):
    seen = {}

    def fake_get_json(url, **kwargs):
        seen["url"] = url
        return {"items": [{"timestamp": "2026090100", "views": 5}]}

    monkeypatch.setattr(attention, "get_json", fake_get_json)
    df = attention.wiki_pageviews("Tesla, Inc.", "20260801", "20260901")

    assert "/Tesla%2C_Inc./daily/20260801/20260901" in seen["url"]
    assert df.loc[0, "page"] == "Tesla, Inc." and df.loc[0, "views"] == 5
    assert df.loc[0, "date"] == pd.Timestamp("2026-09-01")


def test_wiki_search_shapes_opensearch(monkeypatch):
    payload = ["broadcom", ["Broadcom", "Broadcom Inc."], ["", ""],
               ["https://en.wikipedia.org/wiki/Broadcom", "https://en.wikipedia.org/wiki/Broadcom_Inc."]]
    monkeypatch.setattr(attention, "get_json", lambda url, **kw: payload)
    df = attention.wiki_search("broadcom")
    assert df["title"].tolist() == ["Broadcom", "Broadcom Inc."]
    assert df.loc[1, "url"].endswith("Broadcom_Inc.")

    monkeypatch.setattr(attention, "get_json", lambda url, **kw: ["x", [], [], []])
    with pytest.raises(EmptyDataError):
        attention.wiki_search("no such thing")


# --------------------------------------------------------------------------- #
# Google Trends
# --------------------------------------------------------------------------- #
def test_trends_interest_speaks_the_token_handshake(monkeypatch):
    def fake_fetch(url, **kwargs):
        if url.endswith("/explore"):
            req = json.loads(kwargs["params"]["req"])
            assert [c["keyword"] for c in req["comparisonItem"]] == ["nvidia", "amd"]
            widgets = {"widgets": [
                {"id": "RELATED_QUERIES"},
                {"id": "TIMESERIES", "token": "tok123", "request": {"restriction": 1}},
            ]}
            return b")]}'\n" + json.dumps(widgets).encode()
        if "widgetdata/multiline" in url:
            assert kwargs["params"]["token"] == "tok123"
            data = {"default": {"timelineData": [
                {"time": "1756684800", "value": [61, 12]},
                {"time": "1756771200", "value": [64, 15]},
            ]}}
            return b")]}',\n" + json.dumps(data).encode()
        return b""  # cookie warm-up

    monkeypatch.setattr(attention, "fetch", fake_fetch)
    df = attention.trends_interest(("nvidia", "amd"), timeframe="today 3-m")

    assert len(df) == 4
    assert df[df["term"] == "nvidia"]["interest"].tolist() == [61, 64]
    assert df[df["term"] == "amd"]["interest"].tolist() == [12, 15]
    assert df["date"].is_monotonic_increasing


def test_trends_command_caps_at_five_terms(monkeypatch):
    seen = {}

    def fake_interest(terms, timeframe="today 12-m", geo=""):
        seen.update(terms=terms, timeframe=timeframe, geo=geo)
        return pd.DataFrame([{"date": pd.Timestamp("2026-09-01"), "term": terms[0], "interest": 50}])

    monkeypatch.setattr(altdata.attention, "trends_interest", fake_interest)
    result = altdata.trends_interest(terms="a, b, c, d, e, f", geo=" us ")

    assert seen["terms"] == ("a", "b", "c", "d", "e")
    assert seen["geo"] == "us"
    assert altdata.TRENDS_NOTE in result.warnings
    assert any("dropped" in w for w in result.warnings)
    assert result.extra["geo"] == "us"


# --------------------------------------------------------------------------- #
# Job boards
# --------------------------------------------------------------------------- #
def test_greenhouse_board_joins_departments(monkeypatch):
    def fake_get_json(url, **kwargs):
        if url.endswith("/stripe/jobs"):
            return {"jobs": [
                {"id": 1, "title": "Engineer", "updated_at": "2026-09-01T10:00:00-04:00",
                 "location": {"name": "NYC"}, "absolute_url": "https://x/1"},
                {"id": 2, "title": "Recruiter", "updated_at": "2026-08-15T10:00:00-04:00",
                 "location": {"name": "Remote"}, "absolute_url": "https://x/2"},
            ], "meta": {"total": 2}}
        if url.endswith("/stripe/departments"):
            return {"departments": [{"id": 9, "name": "Eng", "jobs": [{"id": 1}]}]}
        raise AssertionError(url)

    monkeypatch.setattr(attention, "get_json", fake_get_json)
    df = attention.greenhouse_board(" Stripe ")

    assert df["title"].tolist() == ["Engineer", "Recruiter"]
    assert df["department"].tolist() == ["Eng", None]
    assert df["posted"].tolist() == ["2026-09-01", "2026-08-15"]


def test_lever_postings_shape_and_unknown_board(monkeypatch):
    postings = [{
        "text": "Forward Deployed Engineer",
        "categories": {"team": "Delivery", "location": "Denver"},
        "createdAt": 1756684800000,
        "hostedUrl": "https://jobs.lever.co/x/1",
    }]
    monkeypatch.setattr(attention, "get_json", lambda url, **kw: postings)
    df = attention.lever_postings("palantir")
    assert df.loc[0, "title"] == "Forward Deployed Engineer"
    assert df.loc[0, "department"] == "Delivery"
    assert df.loc[0, "posted"] == "2025-09-01"

    monkeypatch.setattr(attention, "get_json", lambda url, **kw: {"ok": False})
    with pytest.raises(ProviderError):
        attention.lever_postings("nosuchco")


def test_jobs_board_command_summarises(monkeypatch):
    frame = pd.DataFrame([
        {"title": "A", "department": "Eng", "location": "NYC", "posted": "2026-08-01", "url": "u"},
        {"title": "B", "department": None, "location": "SF", "posted": "2026-09-01", "url": "u"},
        {"title": "C", "department": "Eng", "location": None, "posted": None, "url": "u"},
    ])
    monkeypatch.setattr(altdata.attention, "greenhouse_board", lambda board: frame.copy())
    result = altdata.jobs_board(board=" Stripe ")

    assert result.extra["board"] == "stripe"
    assert result.extra["total"] == 3
    assert result.extra["departments"] == 1
    assert result.extra["by_department"] == {"Eng": 2, "(unassigned)": 1}
    assert all(isinstance(v, int) for v in result.extra["by_department"].values())
    assert result.extra["newest"] == "2026-09-01"
    # Newest first, undated postings last.
    assert result.data["title"].tolist() == ["B", "A", "C"]
