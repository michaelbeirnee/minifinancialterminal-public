"""Digital-attention providers: GDELT, Hacker News, Steam, GitHub, Radar, Stocktwits.

The machine-readable side of attention. GDELT's DOC 2.0 API serves global
news volume and tone with no key (but a hard one-request-per-5-seconds rule —
core.http throttles it). Hacker News rides Algolia's public search, Steam's
charts and player counts are open Web API methods, and Stocktwits' symbol
streams answer without credentials (verified 2026-09; Reddit's public JSON
endpoints are hard-blocked without a registered OAuth app, so Reddit is
deliberately absent). GitHub answers keyless at 60 requests/hour — a free
token in ``MFT_GITHUB_TOKEN`` lifts that to 5k. Cloudflare Radar is the one
source here that requires its (free) token: ``MFT_CLOUDFLARE_API_TOKEN``.
"""
from __future__ import annotations

from typing import Dict, Optional, Sequence, Tuple

import pandas as pd

from ..config import settings
from ..core.caching import TTL_DAILY, TTL_INTRADAY, TTL_QUOTE
from ..core.errors import EmptyDataError, ProviderError
from ..core.http import get_json

GDELT = "https://api.gdeltproject.org/api/v2/doc/doc"
HN = "https://hn.algolia.com/api/v1"
STEAM = "https://api.steampowered.com"
GITHUB = "https://api.github.com"
RADAR = "https://api.cloudflare.com/client/v4/radar"
STOCKTWITS = "https://api.stocktwits.com/api/2"


# --------------------------------------------------------------------------- #
# GDELT — global news volume and tone
# --------------------------------------------------------------------------- #
def _gdelt_series(query: str, mode: str, timespan: str) -> Dict[str, float]:
    data = get_json(GDELT, params={
        "query": query, "mode": mode, "format": "json", "timespan": timespan,
    }, ttl=TTL_INTRADAY)
    if not isinstance(data, dict):
        raise ProviderError("GDELT rate-limited the query — it allows one request every 5 seconds")
    series = (data.get("timeline") or [{}])[0].get("data") or []
    return {p["date"]: p.get("value") for p in series if p.get("date")}


def gdelt_timeline(query: str, timespan: str = "1m") -> pd.DataFrame:
    """Coverage volume (% of all global news GDELT monitors) and average tone.

    Two throttled calls to the DOC 2.0 API, merged on timestamp. ``timespan``
    takes GDELT units: 24h, 1w, 1m, 3m, 1y.
    """
    volume = _gdelt_series(query, "timelinevol", timespan)
    tone = _gdelt_series(query, "timelinetone", timespan)
    if not volume and not tone:
        raise EmptyDataError("GDELT has no coverage matching {!r}".format(query))
    stamps = sorted(set(volume) | set(tone))
    return pd.DataFrame([
        {"date": pd.to_datetime(s, format="%Y%m%dT%H%M%SZ"),
         "volume_pct": volume.get(s), "tone": tone.get(s)}
        for s in stamps
    ])


# --------------------------------------------------------------------------- #
# Hacker News (Algolia)
# --------------------------------------------------------------------------- #
def hn_mentions(query: str, days: int = 90) -> Tuple[pd.DataFrame, pd.DataFrame, int]:
    """Weekly story counts plus the top stories for a query.

    Returns ``(weekly, top, total_hits)``. Counts bucket the newest 1000
    matching stories — callers should surface ``total_hits`` when it exceeds
    that, since the early weeks of a hot topic would be undercounted.
    """
    cutoff = int((pd.Timestamp.utcnow() - pd.Timedelta(days=days)).timestamp())
    newest = get_json("{}/search_by_date".format(HN), params={
        "query": query, "tags": "story", "hitsPerPage": 1000,
        "numericFilters": "created_at_i>{}".format(cutoff),
    }, ttl=TTL_INTRADAY)
    hits = newest.get("hits") or []
    total = int(newest.get("nbHits") or len(hits))
    weeks: Dict[str, int] = {}
    for h in hits:
        stamp = h.get("created_at_i")
        if not stamp:
            continue
        week = (pd.Timestamp(stamp, unit="s") - pd.Timedelta(days=int(
            pd.Timestamp(stamp, unit="s").dayofweek))).strftime("%Y-%m-%d")
        weeks[week] = weeks.get(week, 0) + 1
    weekly = pd.DataFrame(
        [{"week": w, "stories": n} for w, n in sorted(weeks.items())])
    best = get_json("{}/search".format(HN), params={
        "query": query, "tags": "story", "hitsPerPage": 5,
        "numericFilters": "created_at_i>{}".format(cutoff),
    }, ttl=TTL_INTRADAY)
    top = pd.DataFrame([
        {"title": h.get("title"), "points": h.get("points"),
         "comments": h.get("num_comments"),
         "date": str(h.get("created_at") or "")[:10],
         "url": h.get("url") or "https://news.ycombinator.com/item?id={}".format(
             h.get("objectID"))}
        for h in best.get("hits") or []
    ])
    return weekly, top, total


# --------------------------------------------------------------------------- #
# Steam — live engagement for listed gaming names
# --------------------------------------------------------------------------- #
# The most-played feed identifies games only by appid, so the finance-relevant
# ones are named here along with who books the revenue.
STEAM_GAMES: Dict[int, Tuple[str, str]] = {
    730: ("Counter-Strike 2", "Valve (private)"),
    570: ("Dota 2", "Valve (private)"),
    578080: ("PUBG: Battlegrounds", "KRAFTON 259960.KS"),
    271590: ("Grand Theft Auto V", "TTWO"),
    1086940: ("Baldur's Gate 3", "Larian (private)"),
    1172470: ("Apex Legends", "EA"),
    252490: ("Rust", "Facepunch (private)"),
    1938090: ("Call of Duty", "MSFT"),
    1091500: ("Cyberpunk 2077", "CDR.WA"),
    1245620: ("Elden Ring", "7832.T"),
    359550: ("Rainbow Six Siege", "UBI.PA"),
    1085660: ("Destiny 2", "SONY"),
    553850: ("Helldivers 2", "SONY"),
    2767030: ("Marvel Rivals", "NTES"),
    2246340: ("Monster Hunter Wilds", "9697.T"),
    2358720: ("Black Myth: Wukong", "Game Science (private)"),
}


def steam_players() -> pd.DataFrame:
    """Steam's top-100 most-played chart, filtered to the mapped names, with
    live concurrent player counts."""
    data = get_json("{}/ISteamChartsService/GetMostPlayedGames/v1/".format(STEAM),
                    ttl=TTL_INTRADAY)
    ranks = (data.get("response") or {}).get("ranks") or []
    rows = []
    for r in ranks:
        appid = r.get("appid")
        if appid not in STEAM_GAMES:
            continue
        game, ticker = STEAM_GAMES[appid]
        current = None
        try:
            live = get_json(
                "{}/ISteamUserStats/GetNumberOfCurrentPlayers/v1/".format(STEAM),
                params={"appid": appid}, ttl=TTL_QUOTE)
            current = (live.get("response") or {}).get("player_count")
        except ProviderError:
            pass
        rows.append({
            "rank": r.get("rank"), "game": game, "ticker": ticker,
            "current_players": current, "weekly_peak": r.get("peak_in_game"),
            "last_week_rank": r.get("last_week_rank"), "appid": appid,
        })
    if not rows:
        raise EmptyDataError("No mapped games in Steam's most-played chart")
    return pd.DataFrame(rows).sort_values("rank").reset_index(drop=True)


# --------------------------------------------------------------------------- #
# GitHub — developer-tool adoption
# --------------------------------------------------------------------------- #
def _github_headers() -> Dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    if settings.github_token:
        headers["Authorization"] = "Bearer {}".format(settings.github_token)
    return headers


def github_repo(repo: str) -> dict:
    """One repo's adoption snapshot plus its recent release cadence."""
    repo = repo.strip().strip("/")
    meta = get_json("{}/repos/{}".format(GITHUB, repo),
                    headers=_github_headers(), ttl=TTL_INTRADAY)
    releases = []
    try:
        releases = get_json("{}/repos/{}/releases".format(GITHUB, repo),
                            params={"per_page": 10},
                            headers=_github_headers(), ttl=TTL_INTRADAY) or []
    except ProviderError:
        pass  # plenty of big repos cut tags, not releases
    published = sorted(
        (pd.Timestamp(r["published_at"]) for r in releases if r.get("published_at")),
        reverse=True)
    gaps = [(published[i] - published[i + 1]).days for i in range(len(published) - 1)]
    return {
        "repo": meta.get("full_name") or repo,
        "stars": meta.get("stargazers_count"),
        "forks": meta.get("forks_count"),
        "open_issues": meta.get("open_issues_count"),
        "pushed_at": str(meta.get("pushed_at") or "")[:10],
        "latest_release": releases[0].get("tag_name") if releases else None,
        "released_at": str(published[0].date()) if published else None,
        "release_gap_days": round(sum(gaps) / len(gaps)) if gaps else None,
    }


# --------------------------------------------------------------------------- #
# Cloudflare Radar — the one token-gated source here
# --------------------------------------------------------------------------- #
def _radar(path: str, params: dict) -> dict:
    if not settings.cloudflare_api_token:
        raise ProviderError(
            "Cloudflare Radar wants a (free) API token: create one with Radar read "
            "access at dash.cloudflare.com/profile/api-tokens and set MFT_CLOUDFLARE_API_TOKEN")
    data = get_json("{}/{}".format(RADAR, path), params=params, headers={
        "Authorization": "Bearer {}".format(settings.cloudflare_api_token),
    }, ttl=TTL_DAILY)
    if not data.get("success"):
        raise ProviderError("Radar refused the query: {}".format(
            "; ".join(e.get("message", "") for e in data.get("errors") or []) or "unknown error"))
    return data.get("result") or {}


def radar_top_domains(limit: int = 20) -> pd.DataFrame:
    """Cloudflare's estimated most-visited domains."""
    result = _radar("ranking/top", {"limit": limit})
    ranking = next(
        (v for v in result.values()
         if isinstance(v, list) and v and isinstance(v[0], dict) and "domain" in v[0]),
        [])
    if not ranking:
        raise EmptyDataError("Radar returned no ranking rows")
    return pd.DataFrame([
        {"rank": r.get("rank"), "domain": r.get("domain"),
         "categories": ", ".join(c.get("name", "") for c in r.get("categories") or [])}
        for r in ranking
    ])


def radar_domain_rank(domains: Sequence[str], date_range: str = "12w") -> pd.DataFrame:
    """Domain-rank history — a falling rank means rising traffic."""
    wanted = [d.strip().lower() for d in domains if d.strip()]
    result = _radar("ranking/timeseries_groups",
                    {"domains": ",".join(wanted), "dateRange": date_range})
    serie = next(
        (v for v in result.values() if isinstance(v, dict) and "timestamps" in v), {})
    stamps = serie.get("timestamps") or []
    rows = []
    for domain, values in serie.items():
        if domain == "timestamps" or not isinstance(values, list):
            continue
        rows.extend(
            {"date": str(s)[:10], "domain": domain, "rank": v}
            for s, v in zip(stamps, values))
    if not rows:
        raise EmptyDataError("Radar has no rank series for {}".format(", ".join(wanted)))
    return pd.DataFrame(rows).sort_values(["date", "domain"]).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Stocktwits — retail chatter (endpoint verified open, 2026-09)
# --------------------------------------------------------------------------- #
def stocktwits_stream(symbol: str) -> Tuple[pd.DataFrame, dict]:
    """The latest ~30 messages on a symbol plus the stream's own sentiment tags."""
    symbol = symbol.strip().upper()
    data = get_json("{}/streams/symbol/{}.json".format(STOCKTWITS, symbol), ttl=TTL_QUOTE)
    messages = data.get("messages") or []
    rows = []
    for m in messages:
        sentiment = ((m.get("entities") or {}).get("sentiment") or {}).get("basic")
        rows.append({
            "created_at": str(m.get("created_at") or "")[:16].replace("T", " "),
            "user": (m.get("user") or {}).get("username"),
            "followers": (m.get("user") or {}).get("followers"),
            "sentiment": sentiment,
            "body": (m.get("body") or "")[:200],
        })
    if not rows:
        raise EmptyDataError("Stocktwits has no stream for {!r}".format(symbol))
    sym = data.get("symbol") or {}
    tagged = [r["sentiment"] for r in rows if r["sentiment"]]
    meta = {
        "symbol": symbol,
        "title": sym.get("title"),
        "watchlist_count": sym.get("watchlist_count"),
        "bullish": sum(1 for s in tagged if s == "Bullish"),
        "bearish": sum(1 for s in tagged if s == "Bearish"),
        "tagged": len(tagged),
        "messages": len(rows),
    }
    return pd.DataFrame(rows), meta
