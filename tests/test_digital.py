"""Deterministic tests for the digital-attention half of the alt-data menu."""
from __future__ import annotations

import pandas as pd
import pytest

from backend.core.errors import EmptyDataError, ProviderError
from backend.core.registry import REGISTRY
from backend.extensions import altdata
from backend.providers import digital


def test_digital_commands_registered():
    assert {"/altdata/geo/gdelt", "/altdata/hn/mentions", "/altdata/steam/players",
            "/altdata/dev/github", "/altdata/web/top_domains", "/altdata/web/domain_rank",
            "/altdata/social/stocktwits"} <= set(REGISTRY)


# --------------------------------------------------------------------------- #
# GDELT
# --------------------------------------------------------------------------- #
def test_gdelt_merges_volume_and_tone(monkeypatch):
    def fake_get_json(url, params=None, **kw):
        if params["mode"] == "timelinevol":
            return {"timeline": [{"data": [
                {"date": "20260901T000000Z", "value": 0.41},
                {"date": "20260902T000000Z", "value": 0.62},
            ]}]}
        return {"timeline": [{"data": [
            {"date": "20260902T000000Z", "value": -2.1},
            {"date": "20260903T000000Z", "value": -3.4},
        ]}]}

    monkeypatch.setattr(digital, "get_json", fake_get_json)
    df = digital.gdelt_timeline("tariffs", "1m")

    assert len(df) == 3  # the union of both series' stamps
    assert df.iloc[0]["date"] == pd.Timestamp("2026-09-01")
    assert df.iloc[0]["volume_pct"] == 0.41 and pd.isna(df.iloc[0]["tone"])
    assert df.iloc[1]["volume_pct"] == 0.62 and df.iloc[1]["tone"] == -2.1
    assert pd.isna(df.iloc[2]["volume_pct"]) and df.iloc[2]["tone"] == -3.4


# --------------------------------------------------------------------------- #
# Hacker News
# --------------------------------------------------------------------------- #
def test_hn_mentions_buckets_by_week(monkeypatch):
    monday = int(pd.Timestamp("2026-08-31").timestamp())  # a Monday

    def fake_get_json(url, params=None, **kw):
        if url.endswith("/search_by_date"):
            return {"nbHits": 1500, "hits": [
                {"created_at_i": monday + 3600},
                {"created_at_i": monday + 4 * 86400},          # same ISO week
                {"created_at_i": monday - 2 * 86400},          # the week before
            ]}
        return {"hits": [{"title": "Nvidia ships", "points": 900, "num_comments": 400,
                          "created_at": "2026-09-01T10:00:00Z", "objectID": "1",
                          "url": None}]}

    monkeypatch.setattr(digital, "get_json", fake_get_json)
    weekly, top, total = digital.hn_mentions("nvidia", days=30)

    assert total == 1500
    assert weekly["stories"].tolist() == [1, 2]  # prior week, then Monday's week
    assert top.iloc[0]["url"] == "https://news.ycombinator.com/item?id=1"

    monkeypatch.setattr(altdata.digital, "hn_mentions",
                        lambda q, days=90: (weekly, top, total))
    result = altdata.hn_mentions(query="nvidia")
    assert any("newest 1000" in w for w in result.warnings)
    assert result.extra["top"][0]["points"] == 900


# --------------------------------------------------------------------------- #
# Steam
# --------------------------------------------------------------------------- #
def test_steam_players_filters_to_mapped_games(monkeypatch):
    def fake_get_json(url, params=None, **kw):
        if "GetMostPlayedGames" in url:
            return {"response": {"ranks": [
                {"rank": 1, "appid": 730, "last_week_rank": 2, "peak_in_game": 1337437},
                {"rank": 2, "appid": 999999, "last_week_rank": 1, "peak_in_game": 5},
                {"rank": 3, "appid": 578080, "last_week_rank": 3, "peak_in_game": 721474},
            ]}}
        if params["appid"] == 578080:
            raise ProviderError("HTTP 500")
        return {"response": {"player_count": 800000}}

    monkeypatch.setattr(digital, "get_json", fake_get_json)
    df = digital.steam_players()

    assert df["game"].tolist() == ["Counter-Strike 2", "PUBG: Battlegrounds"]
    assert df.iloc[0]["current_players"] == 800000
    assert pd.isna(df.iloc[1]["current_players"])  # the failed live call degrades
    assert df.iloc[1]["ticker"] == "KRAFTON 259960.KS"


# --------------------------------------------------------------------------- #
# GitHub
# --------------------------------------------------------------------------- #
def test_github_repo_snapshot_and_cadence(monkeypatch):
    def fake_get_json(url, params=None, **kw):
        if url.endswith("/releases"):
            return [{"tag_name": "v8.2", "published_at": "2026-08-20T00:00:00Z"},
                    {"tag_name": "v8.1", "published_at": "2026-07-31T00:00:00Z"},
                    {"tag_name": "v8.0", "published_at": "2026-07-01T00:00:00Z"}]
        return {"full_name": "DataDog/datadog-agent", "stargazers_count": 3100,
                "forks_count": 1300, "open_issues_count": 400,
                "pushed_at": "2026-09-07T01:00:00Z"}

    monkeypatch.setattr(digital, "get_json", fake_get_json)
    row = digital.github_repo(" DataDog/datadog-agent ")

    assert row["repo"] == "DataDog/datadog-agent" and row["stars"] == 3100
    assert row["latest_release"] == "v8.2" and row["released_at"] == "2026-08-20"
    assert row["release_gap_days"] == 25  # (20 + 30) / 2
    assert row["pushed_at"] == "2026-09-07"


def test_github_command_warns_on_bad_slugs(monkeypatch):
    def fake_repo(repo):
        if "bad" in repo:
            raise ProviderError("HTTP 404")
        return {"repo": repo, "stars": 1}

    monkeypatch.setattr(altdata.digital, "github_repo", fake_repo)
    result = altdata.dev_github(repos="good/one, bad/one")
    assert len(result.data) == 1
    assert result.warnings and "bad/one" in result.warnings[0]


# --------------------------------------------------------------------------- #
# Cloudflare Radar
# --------------------------------------------------------------------------- #
def test_radar_requires_the_free_token(monkeypatch):
    monkeypatch.setattr(digital.settings, "cloudflare_api_token", None)
    with pytest.raises(ProviderError, match="MFT_CLOUDFLARE_API_TOKEN"):
        digital.radar_top_domains()


def test_radar_parses_defensively(monkeypatch):
    monkeypatch.setattr(digital.settings, "cloudflare_api_token", "tok")

    def fake_get_json(url, params=None, headers=None, **kw):
        assert headers["Authorization"] == "Bearer tok"
        if url.endswith("/ranking/top"):
            return {"success": True, "result": {"meta": {}, "top_0": [
                {"rank": 1, "domain": "google.com", "categories": [{"name": "Search"}]},
            ]}}
        return {"success": True, "result": {"meta": {}, "serie_0": {
            "timestamps": ["2026-09-01T00:00:00Z", "2026-09-02T00:00:00Z"],
            "openai.com": [40, 38],
        }}}

    monkeypatch.setattr(digital, "get_json", fake_get_json)
    top = digital.radar_top_domains()
    assert top.iloc[0]["domain"] == "google.com" and top.iloc[0]["categories"] == "Search"

    ranks = digital.radar_domain_rank(("openai.com",))
    assert ranks["rank"].tolist() == [40, 38]
    assert ranks.iloc[0]["date"] == "2026-09-01"

    monkeypatch.setattr(digital, "get_json", lambda *a, **kw: {
        "success": False, "errors": [{"message": "invalid dateRange"}]})
    with pytest.raises(ProviderError, match="invalid dateRange"):
        digital.radar_top_domains()


# --------------------------------------------------------------------------- #
# Stocktwits
# --------------------------------------------------------------------------- #
def test_stocktwits_stream_tallies_tags(monkeypatch):
    payload = {
        "symbol": {"title": "NVIDIA Corp", "watchlist_count": 1250000},
        "messages": [
            {"created_at": "2026-09-07T12:00:00Z", "body": "moon",
             "user": {"username": "bull1", "followers": 10},
             "entities": {"sentiment": {"basic": "Bullish"}}},
            {"created_at": "2026-09-07T11:59:00Z", "body": "short it",
             "user": {"username": "bear1", "followers": 20},
             "entities": {"sentiment": {"basic": "Bearish"}}},
            {"created_at": "2026-09-07T11:58:00Z", "body": "hmm",
             "user": {"username": "flat1", "followers": 5},
             "entities": {"sentiment": None}},
        ],
    }
    monkeypatch.setattr(digital, "get_json", lambda url, **kw: payload)
    result = altdata.social_stocktwits(symbol=" nvda ")

    assert result.extra["symbol"] == "NVDA"
    assert result.extra["bullish"] == 1 and result.extra["bearish"] == 1
    assert result.extra["tagged"] == 2 and result.extra["messages"] == 3
    assert result.extra["watchlist_count"] == 1250000
    assert result.data.iloc[0]["created_at"] == "2026-09-07 12:00"
