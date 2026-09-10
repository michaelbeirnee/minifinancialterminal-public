"""Attention and hiring alt-data providers: Wikipedia, Google Trends, job boards.

All three are free and key-less. Wikipedia's REST metrics API is the sturdy
one; Google Trends has no official API at all — this module speaks the same
token handshake the pytrends library does, so it is throttled and best-effort
by construction. The job-board endpoints are the public JSON behind
boards.greenhouse.io and jobs.lever.co career pages.
"""
from __future__ import annotations

import json
import time
from typing import Dict, Sequence
from urllib.parse import quote

import pandas as pd

from ..core.caching import TTL_DAILY, TTL_INTRADAY, cached
from ..core.errors import EmptyDataError, ProviderError
from ..core.http import fetch, get_json

WIKI_METRICS = "https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article"
TRENDS = "https://trends.google.com/trends/api"
GREENHOUSE = "https://boards-api.greenhouse.io/v1/boards"
LEVER = "https://api.lever.co/v0/postings"


# --------------------------------------------------------------------------- #
# Wikipedia pageviews
# --------------------------------------------------------------------------- #
def wiki_pageviews(page: str, start: str, end: str, project: str = "en.wikipedia") -> pd.DataFrame:
    """Daily human (non-bot) views for one article; ``start``/``end`` are YYYYMMDD.

    The metrics API does not follow redirects, so ``page`` must be the
    article's canonical title ("Nvidia", "Tesla, Inc."), not a ticker.
    """
    title = quote(page.strip().replace(" ", "_"), safe="")
    url = "{}/{}/all-access/user/{}/daily/{}/{}".format(WIKI_METRICS, project, title, start, end)
    data = get_json(url, ttl=TTL_INTRADAY)
    items = data.get("items") or []
    if not items:
        raise EmptyDataError("No pageviews for {!r}".format(page))
    rows = [
        {
            "date": pd.to_datetime(str(it.get("timestamp", ""))[:8], format="%Y%m%d"),
            "page": page.strip(),
            "views": it.get("views"),
        }
        for it in items
    ]
    return pd.DataFrame(rows)


def wiki_search(query: str, limit: int = 10, project: str = "en.wikipedia") -> pd.DataFrame:
    """Resolve a name to canonical article titles via MediaWiki opensearch."""
    data = get_json(
        "https://{}.org/w/api.php".format(project),
        params={
            "action": "opensearch",
            "search": query,
            "limit": limit,
            "redirects": "resolve",
            "format": "json",
        },
        ttl=TTL_DAILY,
    )
    if not isinstance(data, list) or len(data) < 2 or not data[1]:
        raise EmptyDataError("No Wikipedia article matching {!r}".format(query))
    titles = data[1]
    urls = data[3] if len(data) > 3 and len(data[3]) == len(titles) else [""] * len(titles)
    return pd.DataFrame({"title": titles, "url": urls})


# --------------------------------------------------------------------------- #
# Google Trends (unofficial)
# --------------------------------------------------------------------------- #
_TRENDS_HEADERS = {"Accept": "application/json, text/plain, */*"}


def _trends_payload(body: bytes) -> dict:
    """Google prefixes its JSON with an anti-XSSI line — cut to the first brace."""
    text = body.decode("utf-8", errors="replace")
    brace = text.find("{")
    if brace < 0:
        raise ProviderError("Unrecognised Google Trends response")
    return json.loads(text[brace:])


@cached("attention.trends", ttl=TTL_INTRADAY)
def trends_interest(terms: Sequence[str], timeframe: str = "today 12-m", geo: str = "") -> pd.DataFrame:
    """Interest over time (0-100, relative within this query) for up to 5 terms.

    The handshake: warm the cookie jar, ask /explore for a TIMESERIES widget
    token, then fetch the timeline with it. Tokens pair with the session's
    cookies, so the HTTP cache is bypassed and the shaped frame is memoised
    here instead — one Google round-trip per query per TTL.
    """
    terms = [t for t in terms if t][:5]
    if not terms:
        raise EmptyDataError("No search terms given")
    try:
        fetch("https://trends.google.com/?geo=US", use_cache=False, retries=1)
    except ProviderError:
        pass  # cookie warm-up is best-effort; explore may still succeed
    req = {
        "comparisonItem": [{"keyword": t, "time": timeframe, "geo": geo} for t in terms],
        "category": 0,
        "property": "",
    }

    def handshake() -> dict:
        explore = _trends_payload(
            fetch(
                TRENDS + "/explore",
                params={"hl": "en-US", "tz": "0", "req": json.dumps(req, separators=(",", ":"))},
                headers=_TRENDS_HEADERS,
                use_cache=False,
            )
        )
        widget = next((w for w in explore.get("widgets") or [] if w.get("id") == "TIMESERIES"), None)
        if not widget:
            raise ProviderError("Google Trends returned no timeseries widget for this query")
        return _trends_payload(
            fetch(
                TRENDS + "/widgetdata/multiline",
                params={
                    "hl": "en-US",
                    "tz": "0",
                    "req": json.dumps(widget["request"], separators=(",", ":")),
                    "token": widget["token"],
                },
                headers=_TRENDS_HEADERS,
                use_cache=False,
            )
        )

    # Google burst-limits the pair of handshake calls; a token can also die
    # between them. One quiet redo clears both, anything past that is real.
    try:
        data = handshake()
    except ProviderError:
        time.sleep(3.0)
        try:
            data = handshake()
        except ProviderError as exc:
            raise ProviderError(
                "Google Trends refused the query ({}). The endpoint is unofficial and "
                "rate-limits hard — wait a minute and try again.".format(exc)
            ) from exc
    timeline = (data.get("default") or {}).get("timelineData") or []
    if not timeline:
        raise EmptyDataError("Google Trends returned an empty timeline")
    rows = []
    for point in timeline:
        when = pd.to_datetime(int(point["time"]), unit="s")
        for term, val in zip(terms, point.get("value") or []):
            rows.append({"date": when, "term": term, "interest": val})
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# Public job boards
# --------------------------------------------------------------------------- #
def greenhouse_board(board: str) -> pd.DataFrame:
    """Open postings on a public Greenhouse board (boards.greenhouse.io/<board>)."""
    board = board.strip().lower()
    try:
        payload = get_json("{}/{}/jobs".format(GREENHOUSE, board), ttl=TTL_INTRADAY)
    except ProviderError as exc:
        raise ProviderError("No public Greenhouse board {!r} ({})".format(board, exc)) from exc
    # The jobs list is department-blind; the departments endpoint nests the
    # same jobs under their department, so join the two by job id. Boards
    # without departments configured just leave the column empty.
    dept_by_job: Dict[int, str] = {}
    try:
        depts = get_json("{}/{}/departments".format(GREENHOUSE, board), ttl=TTL_INTRADAY)
        for d in depts.get("departments") or []:
            for j in d.get("jobs") or []:
                dept_by_job[j.get("id")] = d.get("name") or ""
    except ProviderError:
        pass
    rows = [
        {
            "title": j.get("title"),
            "department": dept_by_job.get(j.get("id")) or None,
            "location": (j.get("location") or {}).get("name"),
            "posted": (j.get("updated_at") or "")[:10] or None,
            "url": j.get("absolute_url"),
        }
        for j in payload.get("jobs") or []
    ]
    if not rows:
        raise EmptyDataError("Greenhouse board {!r} has no open postings".format(board))
    return pd.DataFrame(rows)


def lever_postings(company: str) -> pd.DataFrame:
    """Open postings on a public Lever board (jobs.lever.co/<company>)."""
    company = company.strip().lower()
    try:
        data = get_json("{}/{}".format(LEVER, company), params={"mode": "json"}, ttl=TTL_INTRADAY)
    except ProviderError as exc:
        raise ProviderError("No public Lever board {!r} ({})".format(company, exc)) from exc
    if not isinstance(data, list):
        raise ProviderError("No public Lever board {!r}".format(company))
    rows = [
        {
            "title": p.get("text"),
            "department": (p.get("categories") or {}).get("team")
            or (p.get("categories") or {}).get("department"),
            "location": (p.get("categories") or {}).get("location"),
            "posted": pd.to_datetime(p["createdAt"], unit="ms").strftime("%Y-%m-%d")
            if p.get("createdAt")
            else None,
            "url": p.get("hostedUrl"),
        }
        for p in data
    ]
    if not rows:
        raise EmptyDataError("Lever board {!r} has no open postings".format(company))
    return pd.DataFrame(rows)
