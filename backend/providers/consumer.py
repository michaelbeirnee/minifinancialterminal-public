"""Consumer transaction panel: Facteus's free brand insights.

The one genuinely free company-level card panel. Facteus (185M+ US debit and
credit cards, the panel behind their paid Pulse product) publishes a free
brand-insights dashboard at facteus.com/data/brand-insights with ~266 brands
mapped to tickers: monthly extrapolated sales, YoY sales and transaction
growth, quarterly category market share and metro-level activity.

There is no API — the dashboard is a WordPress page whose charts load through
``admin-ajax.php`` guarded only by a nonce embedded in the page itself. So the
provider reads the page once (which also carries the whole brand→ticker map),
lifts the nonces, and speaks the same two AJAX actions the charts do. Nonces
rotate every 12-24h; on a refusal the page is re-fetched once, uncached.

The free layer lags: series run through the last published refresh (the
``updated`` stamp on the insights bundle says when), roughly a quarter behind
the present. That makes it a comps *history* panel — great for calibrating
proxies and reading trend, not for nowcasting the current quarter.
"""
from __future__ import annotations

import json
import re
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

from ..core.caching import TTL_DAILY, TTL_FUNDAMENTAL
from ..core.errors import EmptyDataError, ProviderError
from ..core.http import get_json, get_text

BRAND_PAGE = "https://facteus.com/data/brand-insights/"
AJAX = "https://facteus.com/wp-admin/admin-ajax.php"

# The two AJAX actions the dashboard's charts call, each with its own nonce
# (localized into the page under a different JS variable).
ACTION_CHARTS = "get_brand_chart_shortcode_data"
ACTION_BUNDLE = "get_brand_insights_data"
_NONCE_VAR = {ACTION_CHARTS: "brandChartShortcodes", ACTION_BUNDLE: "btdBrandInsights"}

CHART_TYPES = ("monthly_sales", "yoy_sales_change", "yoy_transactions_change",
               "market_share", "msa_transactions")


def _page_config(var: str, fresh: bool = False) -> dict:
    """One localized JS config object from the brand-insights page.

    ``brandChartShortcodes`` and ``btdBrandInsights`` each carry a nonce plus
    the full brand list. The page is cached, so within a session this costs
    one request; ``fresh`` bypasses the cache when a nonce has gone stale.
    """
    html = get_text(BRAND_PAGE, ttl=TTL_DAILY, use_cache=not fresh)
    m = re.search(r"var {} = (\{{.*?\}});".format(re.escape(var)), html, re.S)
    if not m:
        raise ProviderError(
            "Facteus brand page no longer embeds the {} config — the free "
            "dashboard has likely changed shape".format(var))
    try:
        return json.loads(m.group(1))
    except ValueError as exc:
        raise ProviderError("Facteus {} config is not valid JSON: {}".format(var, exc))


def _ajax(action: str, extra: Dict[str, str]) -> dict:
    """POST one dashboard action, refreshing the page nonce once on refusal."""
    detail = ""
    for fresh in (False, True):
        cfg = _page_config(_NONCE_VAR[action], fresh=fresh)
        data = get_json(AJAX, method="POST",
                        form={"action": action, "nonce": cfg.get("nonce"), **extra},
                        ttl=TTL_FUNDAMENTAL)
        if isinstance(data, dict) and data.get("success"):
            return data.get("data") or {}
        # WP answers HTTP 200 with success:false (or a bare 0/-1) on a stale
        # nonce — never cache-worthy, and worth one fresh-page retry.
        detail = json.dumps(data.get("data")) if isinstance(data, dict) else str(data)
    raise ProviderError("Facteus refused {}: {}".format(action, detail or "no detail"))


def brands() -> pd.DataFrame:
    """The dashboard's whole brand→ticker map (one row per brand)."""
    cfg = _page_config(_NONCE_VAR[ACTION_CHARTS])
    rows = [{"brand_id": b.get("id"), "brand": b.get("title"),
             "ticker": b.get("ticker"), "exchange": b.get("exchange"),
             "slug": b.get("slug")}
            for b in cfg.get("brands") or [] if b.get("id")]
    if not rows:
        raise EmptyDataError("Facteus brand page listed no brands")
    return pd.DataFrame(rows)


def resolve_brand(query: str) -> dict:
    """A ticker ("CMG") or brand name ("chipotle") to one brand row."""
    q = query.strip().upper()
    if not q:
        raise EmptyDataError("No brand given")
    rows = brands().to_dict("records")
    for r in rows:
        if str(r.get("ticker") or "").upper() == q:
            return r
    for r in rows:
        if str(r.get("brand") or "").upper() == q:
            return r
    partial = [r for r in rows if q in str(r.get("brand") or "").upper()]
    if len(partial) == 1 or (partial and len({r["brand"] for r in partial}) == 1):
        return partial[0]
    if partial:
        raise EmptyDataError("{!r} is ambiguous on the Facteus panel: {}".format(
            query, ", ".join(sorted(r["brand"] for r in partial)[:8])))
    raise EmptyDataError(
        "{!r} is not on the Facteus free panel (~266 brands; try /altdata/spend/brands)".format(query))


def _month_series(brand_id: int, chart_type: str) -> Dict[str, Optional[float]]:
    payload = _ajax(ACTION_CHARTS, {"postIds": str(brand_id), "chartType": chart_type})
    chart = payload.get("chartData") or {}
    return {str(p.get("period"))[:10]: p.get("value")
            for p in chart.get("data") or [] if isinstance(p, dict) and p.get("period")}


def brand_monthly(brand_id: int) -> pd.DataFrame:
    """Monthly extrapolated sales with YoY sales/transaction growth, merged.

    Sales come through in dollars; the YoY charts in fractions, scaled here
    to percent so they read like every other *_pct column on the platform.
    """
    sales = _month_series(brand_id, "monthly_sales")
    yoy_sales = _month_series(brand_id, "yoy_sales_change")
    yoy_txn = _month_series(brand_id, "yoy_transactions_change")
    months = sorted(set(sales) | set(yoy_sales) | set(yoy_txn))
    if not months:
        raise EmptyDataError("Facteus returned no monthly series for brand {}".format(brand_id))
    frac = lambda v: round(float(v) * 100, 2) if v is not None else None  # noqa: E731
    return pd.DataFrame([{
        "month": m,
        "sales_usd": round(float(sales[m])) if sales.get(m) is not None else None,
        "sales_yoy_pct": frac(yoy_sales.get(m)),
        "txn_yoy_pct": frac(yoy_txn.get(m)),
    } for m in months])


def brand_compare(brand_ids: Sequence[int], chart_type: str = "yoy_sales_change") -> pd.DataFrame:
    """One YoY series per brand, long format.

    Unlike the single-brand charts, comparison responses arrive already in
    percent — the dashboard scales them server-side.
    """
    payload = _ajax(ACTION_CHARTS, {
        "postIds": ",".join(str(i) for i in brand_ids), "chartType": chart_type})
    chart = payload.get("chartData") or {}
    labels = [str(x)[:10] for x in chart.get("labels") or []]
    rows = []
    for serie in chart.get("series") or []:
        name = serie.get("name")
        for month, value in zip(labels, serie.get("data") or []):
            rows.append({"month": month, "brand": name,
                         "yoy_pct": round(float(value), 2) if value is not None else None})
    if not rows:
        raise EmptyDataError("Facteus returned no comparison series")
    return pd.DataFrame(rows).sort_values(["month", "brand"]).reset_index(drop=True)


def brand_share(brand_id: int) -> pd.DataFrame:
    """Quarterly category market share for a brand and its named competitors.

    ``labels`` names the entities; each series carries a 1-based ``series_id``
    pointing back into that list. Values are fractions of the category.
    """
    payload = _ajax(ACTION_CHARTS, {"postIds": str(brand_id), "chartType": "market_share"})
    chart = payload.get("chartData") or {}
    names: List[str] = list(chart.get("labels") or [])
    rows = []
    for serie in chart.get("data") or []:
        idx = int(serie.get("series_id") or 0) - 1
        name = names[idx] if 0 <= idx < len(names) else "series {}".format(idx + 1)
        for point in serie.get("data") or []:
            value = point.get("value")
            rows.append({"quarter": point.get("label"), "brand": name,
                         "share_pct": round(float(value) * 100, 2) if value is not None else None})
    if not rows:
        raise EmptyDataError("Facteus has no market-share view for brand {}".format(brand_id))
    return pd.DataFrame(rows)


def brand_bundle(brand_id: int) -> Tuple[dict, dict]:
    """The insights bundle: ``(meta, charts)``.

    ``meta`` carries the company name and the panel's own ``updated`` stamp —
    the honest freshness of everything the free layer serves. ``charts``
    includes ``aov_comparison`` (average order value vs the category) and
    ``yoy_forecast_growth`` (quarterly forecast vs actual back to 2020).
    """
    data = _ajax(ACTION_BUNDLE, {"postId": str(brand_id)})
    charts = data.get("charts") or {}
    meta = {"company": data.get("company"), "updated": data.get("updated")}
    return meta, charts
