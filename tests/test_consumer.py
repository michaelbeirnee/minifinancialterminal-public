"""Deterministic tests for the Facteus consumer-spend panel (provider + commands)."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from backend.core.errors import EmptyDataError, ProviderError
from backend.core.registry import REGISTRY
from backend.extensions import altdata
from backend.providers import consumer

PAGE = """
<html><script>
var brandChartShortcodes = {"ajaxUrl":"https://facteus.com/wp-admin/admin-ajax.php","nonce":"aaa111","postId":"26140","brands":[
 {"id":5187,"title":"CHIPOTLE","ticker":"CMG","exchange":"NYSE","slug":"chipotle"},
 {"id":5152,"title":"CAVA","ticker":"CAVA","exchange":"NYSE","slug":"cava"},
 {"id":6454,"title":"STARBUCKS","ticker":"SBUX","exchange":"NASDAQ","slug":"starbucks"},
 {"id":7001,"title":"BURGER KING","ticker":"QSR","exchange":"NYSE","slug":"burger-king"},
 {"id":7002,"title":"BURGERVILLE","ticker":null,"exchange":null,"slug":"burgerville"}]};
var btdBrandInsights = {"ajaxUrl":"https://facteus.com/wp-admin/admin-ajax.php","nonce":"bbb222","brands":[]};
</script></html>
"""


def _mock_page(monkeypatch, calls=None):
    def fake_get_text(url, **kwargs):
        if calls is not None:
            calls.append(kwargs.get("use_cache", True))
        return PAGE

    monkeypatch.setattr(consumer, "get_text", fake_get_text)


def test_spend_commands_registered():
    assert {"/altdata/spend/brands", "/altdata/spend/brand",
            "/altdata/spend/compare", "/altdata/spend/share"} <= set(REGISTRY)


# --------------------------------------------------------------------------- #
# Page config and brand resolution
# --------------------------------------------------------------------------- #
def test_brands_parsed_from_page(monkeypatch):
    _mock_page(monkeypatch)
    df = consumer.brands()
    assert len(df) == 5
    assert df.loc[df["ticker"] == "CMG", "brand_id"].iloc[0] == 5187


def test_resolve_brand_prefers_ticker_then_name(monkeypatch):
    _mock_page(monkeypatch)
    assert consumer.resolve_brand("cmg")["brand_id"] == 5187
    assert consumer.resolve_brand("Starbucks")["brand_id"] == 6454
    # "BURGER" hits both BURGER KING and BURGERVILLE — ambiguous, not a guess.
    with pytest.raises(EmptyDataError):
        consumer.resolve_brand("burger")
    with pytest.raises(EmptyDataError):
        consumer.resolve_brand("wingstop")


def test_page_without_config_raises(monkeypatch):
    monkeypatch.setattr(consumer, "get_text", lambda url, **kw: "<html>redesigned</html>")
    with pytest.raises(ProviderError):
        consumer.brands()


# --------------------------------------------------------------------------- #
# AJAX transport
# --------------------------------------------------------------------------- #
def test_ajax_sends_form_and_refreshes_nonce_on_refusal(monkeypatch):
    page_calls, ajax_forms = [], []
    _mock_page(monkeypatch, page_calls)

    def fake_get_json(url, **kwargs):
        ajax_forms.append(kwargs.get("form"))
        # First attempt: stale nonce; second: success.
        if len(ajax_forms) == 1:
            return {"success": False, "data": {"message": "Invalid nonce"}}
        return {"success": True, "data": {"chartData": {"data": []}}}

    monkeypatch.setattr(consumer, "get_json", fake_get_json)
    out = consumer._ajax(consumer.ACTION_CHARTS, {"postIds": "5187", "chartType": "monthly_sales"})

    assert out == {"chartData": {"data": []}}
    assert [f["action"] for f in ajax_forms] == [consumer.ACTION_CHARTS] * 2
    assert ajax_forms[0]["nonce"] == "aaa111"
    # The retry re-reads the page uncached for a fresh nonce.
    assert page_calls == [True, False]


def test_ajax_gives_up_after_fresh_retry(monkeypatch):
    _mock_page(monkeypatch)
    monkeypatch.setattr(consumer, "get_json",
                        lambda url, **kw: {"success": False, "data": "nope"})
    with pytest.raises(ProviderError):
        consumer._ajax(consumer.ACTION_BUNDLE, {"postId": "5187"})


# --------------------------------------------------------------------------- #
# Shaping
# --------------------------------------------------------------------------- #
def _chart_payload(chart_type, points):
    return {"success": True, "data": {"chartType": chart_type, "chartData": {
        "labels": [p[0] for p in points],
        "data": [{"period": p[0], "value": p[1]} for p in points]}}}


def test_brand_monthly_merges_and_scales_fractions(monkeypatch):
    _mock_page(monkeypatch)

    def fake_get_json(url, **kwargs):
        chart = kwargs["form"]["chartType"]
        if chart == "monthly_sales":
            return _chart_payload(chart, [("2025-11-01", 907915049.6), ("2025-12-01", 845600502.19)])
        if chart == "yoy_sales_change":
            return _chart_payload(chart, [("2025-11-01", 0.1547363031), ("2025-12-01", 0.05532835424)])
        return _chart_payload(chart, [("2025-12-01", 0.087511)])

    monkeypatch.setattr(consumer, "get_json", fake_get_json)
    df = consumer.brand_monthly(5187)

    assert df["month"].tolist() == ["2025-11-01", "2025-12-01"]
    assert df.loc[0, "sales_usd"] == 907915050  # rounded to whole dollars
    assert df.loc[0, "sales_yoy_pct"] == pytest.approx(15.47, abs=0.01)
    assert pd.isna(df.loc[0, "txn_yoy_pct"])  # missing month stays a gap
    assert df.loc[1, "txn_yoy_pct"] == pytest.approx(8.75, abs=0.01)


def test_brand_compare_long_format_keeps_percent(monkeypatch):
    _mock_page(monkeypatch)
    payload = {"success": True, "data": {"chartData": {
        "type": "comparison_line",
        "labels": ["2025-11-01", "2025-12-01"],
        "series": [{"name": "CHIPOTLE", "data": [15.47363031, 5.532835424]},
                   {"name": "CAVA", "data": [7.293949568, 1.073583048]}]}}}
    monkeypatch.setattr(consumer, "get_json", lambda url, **kw: payload)
    df = consumer.brand_compare([5187, 5152])

    assert set(df["brand"]) == {"CHIPOTLE", "CAVA"}
    row = df[(df["month"] == "2025-11-01") & (df["brand"] == "CHIPOTLE")]
    assert row["yoy_pct"].iloc[0] == pytest.approx(15.47, abs=0.01)


def test_brand_share_aligns_series_ids_to_labels(monkeypatch):
    _mock_page(monkeypatch)
    payload = {"success": True, "data": {"chartData": {
        "labels": ["CHIPOTLE", "QDOBA MEXICAN EATS"],
        "data": [
            {"series_id": 1, "data": [{"label": "Q1 '25", "value": 0.4966178401}]},
            {"series_id": 2, "data": [{"label": "Q1 '25", "value": 0.0179}]}]}}}
    monkeypatch.setattr(consumer, "get_json", lambda url, **kw: payload)
    df = consumer.brand_share(5187)

    assert df.loc[df["brand"] == "CHIPOTLE", "share_pct"].iloc[0] == pytest.approx(49.66, abs=0.01)
    assert df.loc[df["brand"] == "QDOBA MEXICAN EATS", "share_pct"].iloc[0] == pytest.approx(1.79, abs=0.01)


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #
def test_spend_brand_command_summarises(monkeypatch):
    monkeypatch.setattr(altdata.consumer, "resolve_brand",
                        lambda q: {"brand_id": 5187, "brand": "CHIPOTLE", "ticker": "CMG"})
    monkeypatch.setattr(altdata.consumer, "brand_monthly", lambda bid: pd.DataFrame([
        {"month": "2025-11-01", "sales_usd": 907915050, "sales_yoy_pct": 15.47, "txn_yoy_pct": 18.35},
        {"month": "2025-12-01", "sales_usd": 845600502, "sales_yoy_pct": 5.53, "txn_yoy_pct": 8.75},
    ]))
    monkeypatch.setattr(altdata.consumer, "brand_bundle", lambda bid: (
        {"company": "CHIPOTLE", "updated": "2026-01-08"},
        {"aov_comparison": {"labels": ["Q3 '24", "Q4 '24"], "company": [19, 19], "category": [21, 22]}}))

    result = altdata.spend_brand(brand="CMG")

    assert result.extra["ticker"] == "CMG"
    assert result.extra["updated"] == "2026-01-08"
    assert result.extra["latest_month"] == "2025-12-01"
    assert result.extra["latest_sales_yoy_pct"] == pytest.approx(5.53)
    assert result.extra["aov_company"] == 19 and result.extra["aov_category"] == 22
    assert any("trails" in w for w in result.warnings)


def test_spend_brand_survives_missing_bundle(monkeypatch):
    monkeypatch.setattr(altdata.consumer, "resolve_brand",
                        lambda q: {"brand_id": 5187, "brand": "CHIPOTLE", "ticker": "CMG"})
    monkeypatch.setattr(altdata.consumer, "brand_monthly", lambda bid: pd.DataFrame([
        {"month": "2025-12-01", "sales_usd": 845600502, "sales_yoy_pct": 5.53, "txn_yoy_pct": None}]))

    def boom(bid):
        raise ProviderError("bundle down")

    monkeypatch.setattr(altdata.consumer, "brand_bundle", boom)
    result = altdata.spend_brand(brand="CMG")
    assert result.extra["updated"] is None
    assert any("bundle unavailable" in w for w in result.warnings)


def test_spend_compare_needs_two_brands_and_a_known_metric(monkeypatch):
    with pytest.raises(EmptyDataError):
        altdata.spend_compare(brands="CMG", metric="sales")
    with pytest.raises(EmptyDataError):
        altdata.spend_compare(brands="CMG, CAVA", metric="velocity")

    seen = {}
    monkeypatch.setattr(altdata.consumer, "resolve_brand",
                        lambda q: {"brand_id": {"CMG": 5187, "CAVA": 5152}[q], "brand": q, "ticker": q})

    def fake_compare(ids, chart):
        seen["ids"], seen["chart"] = list(ids), chart
        return pd.DataFrame([{"month": "2025-12-01", "brand": "CMG", "yoy_pct": 5.53}])

    monkeypatch.setattr(altdata.consumer, "brand_compare", fake_compare)
    result = altdata.spend_compare(brands="CMG, CAVA", metric="transactions")

    assert seen["ids"] == [5187, 5152]
    assert seen["chart"] == "yoy_transactions_change"
    assert result.extra["brands"] == {"CMG": "CMG", "CAVA": "CAVA"}


def test_spend_brands_command_filters(monkeypatch):
    _mock_page(monkeypatch)
    result = altdata.spend_brands(query="burger")
    assert sorted(result.data["brand"]) == ["BURGER KING", "BURGERVILLE"]
    with pytest.raises(EmptyDataError):
        altdata.spend_brands(query="zzz-no-such")


def test_spend_share_command_names_competitors(monkeypatch):
    monkeypatch.setattr(altdata.consumer, "resolve_brand",
                        lambda q: {"brand_id": 5187, "brand": "CHIPOTLE", "ticker": "CMG"})
    monkeypatch.setattr(altdata.consumer, "brand_share", lambda bid: pd.DataFrame([
        {"quarter": "Q4 '24", "brand": "CHIPOTLE", "share_pct": 49.99},
        {"quarter": "Q1 '25", "brand": "CHIPOTLE", "share_pct": 49.66},
        {"quarter": "Q4 '24", "brand": "TACO BELL", "share_pct": 40.0},
        {"quarter": "Q1 '25", "brand": "TACO BELL", "share_pct": 40.2},
    ]))
    result = altdata.spend_share(brand="CMG")
    assert result.extra["latest_quarter"] == "Q1 '25"
    assert result.extra["competitors"] == ["TACO BELL"]
    assert result.extra["latest_share"]["CHIPOTLE"] == pytest.approx(49.66)
