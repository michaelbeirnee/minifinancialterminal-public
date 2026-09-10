"""Quantitative momentum, the way Gray and Vogel build it.

The stocks tab already carries a momentum screen — 52-week leaders still near
their highs, read from provider quote fields. This module is the other kind of
momentum funnel: the academic construction from *Quantitative Momentum* (Gray
& Vogel, 2016), computed from the price series itself rather than from quote
snapshots, and it gets its own generator tab because its claim is different in
kind. The stocks screen asks "what has run and is still running"; this one
restates a specific published strategy — generic 12-2 momentum, then a quality
cut on *how* the return was earned.

The construction, in the book's order:

1. **Universe** — liquid mid/large caps. Here that is the constituents of a
   chosen index, which is also what keeps the download to one batched request.
2. **Generic momentum** — the total return from twelve months back to one
   month back. The most recent month is excluded because it tends to reverse
   (Jegadeesh's short-term reversal), so the freshest month of tape is
   deliberately not part of the measurement.
3. **The momentum leg** — the top decile of that ranking.
4. **Quality of the path** — Da, Gurun and Warachka's frog-in-the-pan
   measure: ``FIP = sign(return) * (%down days - %up days)`` over the same
   window. A winner built from many small up days (FIP deeply negative)
   behaves differently from one built from a few jumps: continuous information
   diffuses slowly and underreaction persists, discrete jumps are repriced at
   once. The book keeps the smoothest half of the decile.
5. **Seasonality** — the book rebalances quarterly at the ends of February,
   May, August and November, ahead of quarter-end window dressing and
   tax-motivated selling. A screen run today is a reading between rebalances,
   and the result says when the next canonical window falls.

The heavy step — one batched panel download and the per-name path arithmetic —
is cached daily with the gate parameters kept out of the key, so retuning the
decile or the quality cut re-reads a dict instead of re-downloading an index.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from ..core.caching import TTL_DAILY, cached
from ..core.errors import EmptyDataError
from ..core.models import Result
from ..core.registry import command, resolve_provider
from ..thesis import sources
from .thesis_candidates import _finish

_QM_ATTENTION_ONLY = (
    "Quantitative momentum is an attention signal, not a recommendation. The "
    "evidence behind the construction is decades of decile portfolios, not "
    "any single name; the strategy's history includes multi-year droughts and "
    "crashes near half its value; and a smooth path says how a return was "
    "earned, not whether it continues. Verify what changed at the business "
    "before promoting a thesis."
)

#: Share of the measured window's rows a constituent must cover to be ranked.
#: A listing that joined the window late would otherwise carry a momentum
#: computed over a different, shorter period than every other row's.
_QM_MIN_COVERAGE = 0.95

#: Daily observations a series needs inside the measured window before its
#: up-day/down-day balance means anything.
_QM_MIN_OBS = 40

#: The months whose ends the book rebalances at — ahead of quarter-end window
#: dressing and the tax-motivated selling that clusters into December.
_QM_SEASON_MONTHS = (2, 5, 8, 11)

#: Composite universes the provider has no single membership table for.
#: ``sp900`` is the S&P 500 plus the S&P 400 — every US large and mid cap,
#: the closest listed match to the book's NYSE top-40% universe. A symbol in
#: both halves keeps one slot.
_QM_COMBINED = {"sp900": ("sp500", "sp400")}


def _next_rebalance(after: Any) -> str:
    """The first canonical rebalance date on or after ``after``."""
    from datetime import date, timedelta

    if isinstance(after, str):
        after = date.fromisoformat(after)
    year, month = after.year, after.month
    for _ in range(13):
        if month in _QM_SEASON_MONTHS:
            month_end = (date(year + (month == 12), month % 12 + 1, 1)
                         - timedelta(days=1))
            if month_end >= after:
                return str(month_end)
        month += 1
        if month == 13:
            month, year = 1, year + 1
    return str(after)


def _membership(index: str) -> Dict[str, str]:
    """Symbol → issuer for one universe, composite universes merged and deduped."""
    from ..providers import markets
    from .screener import _norm_sym

    names: Dict[str, str] = {}
    for part in _QM_COMBINED.get(index, (index,)):
        members = markets.index_constituents(part)
        for member in members.to_dict("records"):
            symbol = _norm_sym(str(member.get("symbol") or ""))
            if symbol:
                names.setdefault(symbol, str(member.get("name") or symbol))
    if not names:
        raise EmptyDataError("Index {!r} produced no members".format(index))
    return names


def _path_stats(window: pd.DataFrame, cut: Any) -> Dict[str, Dict[str, Optional[float]]]:
    """Momentum and path quality for every column of one price window.

    ``cut`` is the close the momentum is measured TO — a timestamp on the
    panel's own timeline, so a symbol with holes still splits at the same
    boundary as every other symbol. The screen and the backtest both rank on
    exactly this arithmetic, which is the point of it being one function.
    """
    stats: Dict[str, Dict[str, Optional[float]]] = {}
    for symbol in window.columns:
        series = window[symbol].dropna()
        measured = series.loc[:cut]
        if len(measured) < _QM_MIN_OBS:
            continue
        first, last = float(measured.iloc[0]), float(measured.iloc[-1])
        if first <= 0 or last <= 0:
            continue
        momentum = last / first - 1.0
        daily = measured.pct_change().dropna()
        if len(daily) < _QM_MIN_OBS - 1:
            continue
        positive = float((daily > 0).mean())
        negative = float((daily < 0).mean())
        direction = 1.0 if momentum > 0 else -1.0 if momentum < 0 else 0.0
        skipped = None
        tail = series.loc[cut:]
        if len(tail) > 1:
            skipped = float(tail.iloc[-1]) / last - 1.0
        stats[symbol] = {
            "momentum": momentum,
            "fip": direction * (negative - positive),
            "positive_days": positive,
            "negative_days": negative,
            "skipped": skipped,
        }
    return stats


def _select(stats: Dict[str, Dict[str, Optional[float]]], momentum_pct: float,
            quality_pct: float) -> Tuple[list, list, int]:
    """The book's two cuts: (full ranking, momentum leg smoothest-first, kept)."""
    ranked = sorted(stats.items(), key=lambda kv: kv[1]["momentum"], reverse=True)
    leg = ranked[:max(1, int(round(len(ranked) * momentum_pct / 100.0)))]
    # Smoothest first: for a winner FIP is negative when up days outnumber
    # down days, so ascending order is the book's quality ranking.
    leg = sorted(leg, key=lambda kv: kv[1]["fip"])
    kept = max(1, int(round(len(leg) * quality_pct / 100.0)))
    return ranked, leg, kept


@cached("thesis.quant_momentum.v2", ttl=TTL_DAILY)
def _momentum_panel(index: str, lookback_days: int, skip_days: int) -> Dict[str, Any]:
    """One batched download and the per-name path arithmetic, cached daily.

    Everything the decile gate and the quality cut do *not* depend on lives
    here, so retuning them re-reads this dict rather than re-downloading an
    index. The imports are lazy for the same reason they are in the factor
    scanner: the screener owns the one batched download path and the symbol
    spelling that makes Wikipedia's BRK.B meet Yahoo's BRK-B.
    """
    from datetime import date, timedelta

    from .screener import _close_panel_bulk

    names = _membership(index)

    # Trading days to calendar days, with slack for holiday runs.
    start = str(date.today() - timedelta(days=int(lookback_days * 1.6) + 10))
    panel = _close_panel_bulk(sorted(names), start)
    window = panel.tail(int(lookback_days))
    if len(window) <= skip_days + _QM_MIN_OBS:
        raise EmptyDataError(
            "Only {} trading days arrived for a {}-day window".format(
                len(window), lookback_days))
    # Coverage is judged on the window actually measured, not the padded
    # download — a name listed just before the window began covers it fully
    # and deserves its rank; the download's slack rows are not evidence.
    coverage = window.notna().mean()
    thin = int((coverage < _QM_MIN_COVERAGE).sum())
    window = window.loc[:, coverage >= _QM_MIN_COVERAGE]
    if window.shape[1] < 8:
        raise EmptyDataError(
            "Only {} of {} {} members carried enough history to rank".format(
                window.shape[1], len(names), index))
    # The close the momentum is measured TO — a timestamp on the panel's own
    # timeline, so a symbol with holes still splits at the same boundary as
    # every other symbol rather than at its own row count.
    cut = window.index[-(skip_days + 1)] if skip_days else window.index[-1]

    stats = _path_stats(window, cut)
    if not stats:
        raise EmptyDataError(
            "No {} constituent carried enough history to measure".format(index))
    return {
        "as_of": str(window.index[-1].date()),
        "names": names,
        "thin_dropped": thin,
        "stats": stats,
    }


def _qm_score(row: Dict[str, Any]) -> float:
    """Momentum percentile plus the smoothness the quality cut selects on.

    ``-fip`` is positive for a smooth winner and negative for a choppy one,
    so smooth rows outrank choppy rows of similar strength and the log's
    strength measure is continuous rather than a family label. Explicit
    ``None`` checks, because a genuine 0.0 rank is a value, not an absence.
    """
    rank = row.get("momentum_rank")
    fip = row.get("fip")
    score = float(rank) if isinstance(rank, (int, float)) else 0.0
    if isinstance(fip, (int, float)):
        score -= float(fip)
    return score


@command("/thesis/quantitative_momentum", providers=("yahoo",),
         summary="Gray & Vogel's 12-2 winners with the smoothest paths")
def quantitative_momentum(index: str = "sp500", lookback_days: int = 252,
                          skip_days: int = 21, momentum_pct: float = 10.0,
                          quality_pct: float = 50.0, include_choppy: bool = False,
                          limit: int = 20,
                          provider: Optional[str] = None) -> Result:
    """The book's construction: 12-2 momentum decile, frog-in-the-pan cut.

    ``momentum_pct`` is the share of the measured universe the momentum leg
    keeps and ``quality_pct`` the share of that leg surviving the smoothness
    re-rank, both in percent — 10 then 50 reproduces the book. The ranking is
    relative strength, so the leg exists in a down market too; the emitted
    families are ``smooth_momentum`` and (behind ``include_choppy``) the
    ``choppy_momentum`` names the quality cut removed, so the signal log can
    grade the cut itself.
    """
    src = resolve_provider(provider, ("yahoo",))
    index = str(index).strip().lower()
    lookback_days = max(120, min(int(lookback_days), 756))
    skip_days = max(0, min(int(skip_days), 63))
    momentum_pct = max(2.0, min(float(momentum_pct), 50.0))
    quality_pct = max(10.0, min(float(quality_pct), 100.0))
    limit = max(1, min(int(limit), 40))

    built = _momentum_panel(index, lookback_days, skip_days)
    stats = built["stats"]
    measured = len(stats)

    ranked, leg, smooth_kept = _select(stats, momentum_pct, quality_pct)
    # Percentile among everything measured, 1.0 the strongest.
    rank_pct = {symbol: 1.0 - position / max(measured - 1, 1)
                for position, (symbol, _) in enumerate(ranked)}

    rows: List[Dict[str, Any]] = []
    for position, (symbol, stat) in enumerate(leg):
        smooth = position < smooth_kept
        if not smooth and not include_choppy:
            continue
        rows.append({
            "symbol": symbol,
            "issuer": built["names"].get(symbol, symbol),
            "family": "smooth_momentum" if smooth else "choppy_momentum",
            "momentum_12_2": round(stat["momentum"], 4),
            "momentum_rank": round(rank_pct[symbol], 4),
            "fip": round(stat["fip"], 4),
            "positive_days": round(stat["positive_days"], 4),
            "negative_days": round(stat["negative_days"], 4),
            "skipped_month": (round(stat["skipped"], 4)
                              if stat.get("skipped") is not None else None),
            "action": "investigate",
        })
    if not rows:
        raise EmptyDataError(
            "No {} constituent survived the momentum and quality cuts "
            "({} names measured)".format(index, measured))

    # One company, one card: share classes ride the same tape into two
    # near-identical rows, and two of them is one candidate counted twice.
    # The stronger score keeps the slot; the parenthetical stripped here is
    # Wikipedia's "(Class A)".
    rows.sort(key=_qm_score, reverse=True)
    seen: set = set()
    deduped: List[Dict[str, Any]] = []
    for row in rows:
        key = row["issuer"].partition(" (")[0].strip().casefold()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(row)

    params = {"index": index, "lookback_days": lookback_days,
              "skip_days": skip_days, "momentum_pct": momentum_pct,
              "quality_pct": quality_pct, "include_choppy": include_choppy,
              "limit": limit}
    return _finish(
        deduped, category=sources.QUANTITATIVE_MOMENTUM, limit=limit,
        provider=src, params=params,
        what="No quantitative-momentum rows survived",
        family=lambda row: row["family"],
        score=_qm_score,
        hydrate=("market_cap", "sector"),
        keep=("sector", "market_cap", "momentum_12_2", "momentum_rank", "fip",
              "positive_days", "negative_days", "skipped_month"),
        warning=_QM_ATTENTION_ONLY,
        as_of=built["as_of"],
        extra={"universe": index, "measured": measured,
               "thin_dropped": built.get("thin_dropped", 0),
               "momentum_leg": len(leg), "smooth_kept": smooth_kept,
               "rebalance_months": "Feb / May / Aug / Nov",
               "next_rebalance": _next_rebalance(built["as_of"])},
    )


# --------------------------------------------------------------------------- #
# The strategy walked forward
# --------------------------------------------------------------------------- #
_QM_BACKTEST_WARNING = (
    "This reconstruction holds today's index membership fixed through the "
    "whole span, so every name that fell out of the index — the failure mode "
    "momentum strategies own — is invisible, and the result is flattered by "
    "survivorship. Costs, slippage and taxes are not modelled, the span is a "
    "single short sample, and the book's own record includes multi-year "
    "droughts no backtest this length can show. Evidence about the "
    "construction, never a forecast."
)

#: The equal-weight portfolio's leg at each rebalance is only trusted when at
#: least this many names could be measured — same floor as the screen.
_QM_BT_MIN_MEASURED = 8

#: The benchmark leg downloaded alongside the members. Never a constituent.
_QM_BENCHMARK = "SPY"

#: Month the backtest's rebalance calendar is anchored to. Stepping whole
#: holds from a November month-end lands the default quarterly hold exactly
#: on the book's Feb / May / Aug / Nov calendar; any other hold keeps exact
#: ``hold_months`` spacing from the same anchor.
_QM_ANCHOR_MONTH = 11


def _stat_block(daily: pd.Series) -> Dict[str, Optional[float]]:
    """Total, CAGR, vol (full and downside) and max drawdown of one series."""
    curve = (1.0 + daily.fillna(0.0)).cumprod()
    n = len(curve)
    if not n:
        return {"total_return": None, "cagr": None, "vol_annual": None,
                "downside_vol": None, "max_drawdown": None}
    total = float(curve.iloc[-1]) - 1.0
    down = daily[daily < 0]
    return {
        "total_return": round(total, 4),
        "cagr": round(float(curve.iloc[-1]) ** (252.0 / n) - 1.0, 4),
        "vol_annual": round(float(daily.std(ddof=1)) * 252.0 ** 0.5, 4),
        "downside_vol": (round(float(down.std(ddof=1)) * 252.0 ** 0.5, 4)
                         if len(down) > 1 else 0.0),
        "max_drawdown": round(float((curve / curve.cummax() - 1.0).min()), 4),
    }


def _drawdown_episodes(daily: pd.Series, top: int = 3) -> List[Dict[str, Any]]:
    """The worst peak-to-trough episodes, deepest first, with their dates.

    An episode opens the day the curve first sits under its running peak and
    closes the day it regains it; one still open at the end of the sample
    reports ``recovered: None``. ``trading_days`` runs peak to recovery (or
    to the sample's end while still under water).
    """
    curve = (1.0 + daily.fillna(0.0)).cumprod()
    dd = curve / curve.cummax() - 1.0
    spans: List[Tuple[int, Optional[int]]] = []
    start: Optional[int] = None
    for i, value in enumerate(dd):
        if value < 0 and start is None:
            start = i - 1 if i else 0
        elif value == 0 and start is not None:
            spans.append((start, i))
            start = None
    if start is not None:
        spans.append((start, None))
    episodes = []
    for s, e in spans:
        segment = dd.iloc[s:(e + 1) if e is not None else len(dd)]
        episodes.append({
            "peak": str(dd.index[s].date()),
            "trough": str(segment.idxmin().date()),
            "depth": round(float(segment.min()), 4),
            "recovered": str(dd.index[e].date()) if e is not None else None,
            "trading_days": int((e if e is not None else len(dd) - 1) - s),
        })
    episodes.sort(key=lambda episode: episode["depth"])
    return episodes[:top]


def _risk_vs_benchmark(strategy: pd.Series,
                       bench: Optional[pd.Series]) -> Optional[Dict[str, Any]]:
    """How the walk's tape moves against the benchmark's, day by day.

    Beta and correlation say how much of the ride is the market; the vol
    ratio and tracking error say how much rougher it is; the information
    ratio grades the active return against that roughness. Degenerate
    inputs (a flat series) surrender the affected fields as None rather
    than emitting NaN.
    """
    if bench is None:
        return None
    pair = pd.DataFrame({"s": strategy, "b": bench}).dropna()
    if len(pair) < 60:
        return None
    var_b = float(pair["b"].var(ddof=1))
    vol_s = float(pair["s"].std(ddof=1)) * 252.0 ** 0.5
    vol_b = float(pair["b"].std(ddof=1)) * 252.0 ** 0.5
    active = pair["s"] - pair["b"]
    te = float(active.std(ddof=1)) * 252.0 ** 0.5
    active_annual = float(active.mean()) * 252.0
    # Cumprod-then-pct_change leaves ~1e-16 jitter on even a perfectly flat
    # tape, so "no variance" is a threshold, not an equality: anything this
    # far below a real market's vol is float dust, and a statistic computed
    # from dust is refused rather than reported.
    flat_s, flat_b, flat_active = (v < 1e-10 for v in (vol_s, vol_b, te))
    return _finite({
        "beta": (None if flat_b
                 else round(float(pair["s"].cov(pair["b"])) / var_b, 4)),
        "correlation": (None if flat_b or flat_s
                        else round(float(pair["s"].corr(pair["b"])), 4)),
        "vol_ratio": None if flat_b else round(vol_s / vol_b, 4),
        "tracking_error": round(te, 4),
        "active_return_annual": round(active_annual, 4),
        "information_ratio": (None if flat_active
                              else round(active_annual / te, 4)),
        "observations": int(len(pair)),
    })


# --------------------------------------------------------------------------- #
# The walk graded against the academy: CAPM, Fama-French 3, Carhart 4
# --------------------------------------------------------------------------- #

#: Ken French's data library publishes the factor series the momentum
#: literature is graded against. Both files are daily, in percent, and lag
#: the tape by a month or so — the regression sample simply stops where the
#: published factors do.
_FF_LIBRARY = ("https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
               "{}_CSV.zip")

#: Model name → the regressors it draws from the joined factor frame. CAPM
#: is the market alone; adding SMB and HML makes Fama-French's three; adding
#: UMD makes Carhart's four — the row whose job is to absorb this strategy's
#: alpha, since UMD *is* the return being harvested.
_QM_FACTOR_MODELS = {
    "capm": ("mkt_rf",),
    "ff3": ("mkt_rf", "smb", "hml"),
    "carhart4": ("mkt_rf", "smb", "hml", "umd"),
}


def _french_daily(stem: str) -> pd.DataFrame:
    """One daily CSV from the French library: header-mapped, percent → decimal.

    The files open with prose, then the column header, then ``YYYYMMDD`` rows;
    the last labelled line before the data is taken as the header so the prose
    above it never matters. French's missing-value sentinels (−99 and below)
    become NaN before the percent scaling.
    """
    import io
    import zipfile

    from ..core.http import fetch

    raw = fetch(_FF_LIBRARY.format(stem), ttl=TTL_DAILY)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        text = archive.read(archive.namelist()[0]).decode("latin-1")
    header: List[str] = []
    dates: List[str] = []
    rows: List[List[float]] = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) > 1 and len(parts[0]) == 8 and parts[0].isdigit():
            values = [float(p) for p in parts[1:] if p]
            if header and len(values) >= len(header):
                dates.append(parts[0])
                rows.append(values[:len(header)])
        elif not rows and len(parts) > 1 and parts[1]:
            header = [p.lower().replace("-", "_") for p in parts[1:] if p]
    if not rows:
        raise EmptyDataError(
            "Unrecognised layout in French file {!r}".format(stem))
    frame = pd.DataFrame(rows, columns=header,
                         index=pd.to_datetime(dates, format="%Y%m%d"))
    return frame.mask(frame <= -99.0) / 100.0


@cached("thesis.ff_factors_daily.v1", ttl=TTL_DAILY)
def _factor_history() -> pd.DataFrame:
    """Daily mkt_rf / smb / hml / rf / umd as decimals, one joined frame.

    Trimmed to the last twelve years — comfortably past the ten the backtest
    can simulate — so the cached blob stays small.
    """
    three = _french_daily("F-F_Research_Data_Factors_daily")
    umd = _french_daily("F-F_Momentum_Factor_daily").rename(columns={"mom": "umd"})
    joined = three.join(umd, how="inner").dropna()
    missing = {"mkt_rf", "smb", "hml", "rf", "umd"} - set(joined.columns)
    if missing:
        raise EmptyDataError(
            "French library did not carry {}".format(sorted(missing)))
    return joined.tail(252 * 12)


def _finite(value: Any) -> Any:
    """Non-finite floats → None, recursively — a degenerate regression (zero
    residual or zero variance) must not put an inf/NaN into a JSON payload."""
    import math

    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _factor_models(daily: Dict[str, List[Any]]) -> Dict[str, Any]:
    """The walk's daily excess returns regressed on the published factors.

    One inner join of the simulated days against the factor calendar, then
    the same OLS the insights tab runs (``factor_regression``) once per model.
    ``alpha_annual`` is the daily intercept × 252 and the t-stats are plain
    OLS — context for the construction, not an inference engine.
    """
    from ..factors.models import factor_regression

    factors = _factor_history()
    strategy = pd.Series(daily["strategy"],
                         index=pd.to_datetime(daily["dates"]), dtype=float)
    joined = factors.reindex(strategy.index).dropna()
    if len(joined) < 60:
        raise EmptyDataError(
            "Only {} simulated days overlap the published factor series".format(
                len(joined)))
    excess = strategy.loc[joined.index] - joined["rf"]
    return {
        "from": str(joined.index[0].date()),
        "to": str(joined.index[-1].date()),
        "observations": int(len(joined)),
        "factors_published_through": str(factors.index[-1].date()),
        "models": {name: _finite(factor_regression(excess, joined[list(cols)]))
                   for name, cols in _QM_FACTOR_MODELS.items()},
    }


def _market_caps(symbols: List[str]) -> Dict[str, Optional[float]]:
    """Symbol → market cap, from the one bulk listed-company table."""
    from .screener import _listed_lookup

    lookup, _ = _listed_lookup()
    return {symbol: (lookup.get(symbol) or {}).get("market_cap")
            for symbol in symbols}


def _cap_weights(chosen: List[str], caps: Dict[str, Optional[float]],
                 at_formation: pd.Series,
                 at_end: pd.Series) -> Tuple[pd.Series, int]:
    """Formation-day cap weights: today's cap walked back along the tape.

    cap(t) ≈ cap_today × price(t) / price_today — exact up to share-count
    changes (buybacks and issuance), since the panel's closes are already
    split-adjusted. Only the *relative* weights matter, so the approximation
    holds well over the spans this backtest walks. A name the cap table
    lacks takes the median base of the names it has — a neutral slot, never
    an ejection, because weighting must not change the selection. With no
    caps at all the tranche falls back to equal weight. The second return
    value counts the names that needed a fallback.
    """
    base: Dict[str, float] = {}
    for symbol in chosen:
        cap = caps.get(symbol)
        now = float(at_formation.get(symbol) or 0.0)
        end = float(at_end.get(symbol) or 0.0)
        if cap and now > 0 and end > 0:
            base[symbol] = float(cap) * now / end
    gaps = len(chosen) - len(base)
    if not base:
        return pd.Series(1.0 / len(chosen), index=chosen), gaps
    median = sorted(base.values())[len(base) // 2]
    weights = pd.Series([base.get(symbol, median) for symbol in chosen],
                        index=chosen)
    return weights / weights.sum(), gaps


@cached("thesis.quant_momentum_backtest.v5", ttl=TTL_DAILY)
def _strategy_backtest(index: str, years: int, lookback_days: int,
                       skip_days: int, momentum_pct: float,
                       quality_pct: float, hold_months: int,
                       overlap: bool, drift: bool,
                       weighting: str) -> Dict[str, Any]:
    """Walk the construction through history on one panel, cached daily.

    At each formation month-end the selection is recomputed from prices up to
    that day only — the same ``_path_stats``/``_select`` arithmetic the live
    screen runs — and each selection is held equal-weight for ``hold_months``
    months. Without overlap the whole portfolio is remade when the hold ends,
    on month-ends stepped from the November anchor, so the default quarterly
    hold reproduces the book's Feb / May / Aug / Nov calendar. With overlap a
    new tranche forms every month-end regardless of the hold — Jegadeesh and
    Titman's overlapping portfolios — so capital averages the staggered
    selections still inside their hold and only the expiring slice trades
    each month. A name qualifies at a given formation only once it covers
    the measurement window the way the screen requires (the same
    ``_QM_MIN_COVERAGE`` floor), which is how a recent listing joins the
    walk partway through instead of truncating it — and why it joins with a
    momentum measured over the same window as everyone else's.

    ``weighting`` sizes the buys at each formation: ``"equal"`` is the
    book's construction, ``"cap"`` sizes by market value (today's caps
    walked back along each name's price path — see ``_cap_weights``).
    ``drift`` decides what happens between remakes: True buys those weights
    at formation and then holds the shares, so winners drift to larger
    weights until the next trade — what a monthly or quarterly rebalancer
    actually owns; False rebalances back to the formation weights every
    day — the academic portfolio, tidier but not tradable at this cadence.
    """
    from datetime import date, timedelta

    from .screener import _close_panel_bulk

    names = _membership(index)
    start = str(date.today()
                - timedelta(days=int(years * 365 + lookback_days * 1.6) + 10))
    panel = _close_panel_bulk(sorted(names) + [_QM_BENCHMARK], start)
    spy = panel[_QM_BENCHMARK] if _QM_BENCHMARK in panel.columns else None
    if spy is not None:
        panel = panel.drop(columns=[_QM_BENCHMARK])
    if panel.shape[1] < _QM_BT_MIN_MEASURED:
        raise EmptyDataError(
            "Only {} of {} {} members returned prices".format(
                panel.shape[1], len(names), index))

    idx = panel.index
    rets = panel.pct_change()
    hold_months = int(hold_months)
    # Last trading day of each month, with a full window behind it and at
    # least one tradable day ahead.
    month_ends = [i for i in range(len(idx) - 1)
                  if idx[i + 1].month != idx[i].month
                  and i + 1 >= int(lookback_days)]
    # Months counted absolutely (year * 12 + month) so the schedule steps
    # exactly hold_months apart across year ends; a hold that divides twelve
    # lands on the same months every year, the November anchor included.
    def _off_anchor(i: int) -> int:
        return (idx[i].year * 12 + idx[i].month - _QM_ANCHOR_MONTH) % hold_months

    form_ks = [k for k, i in enumerate(month_ends)
               if overlap or _off_anchor(i) == 0]
    if len(form_ks) < 2:
        raise EmptyDataError(
            "Only {} rebalance dates fit inside {} years after the {}-day "
            "lookback".format(len(form_ks), years, lookback_days))

    caps: Dict[str, Optional[float]] = {}
    filled = last_close = None
    if weighting == "cap":
        caps = _market_caps(list(panel.columns))
        filled = panel.ffill()
        last_close = filled.iloc[-1]

    selections: Dict[int, set] = {}
    tranches: List[pd.Series] = []
    records: List[Dict[str, Any]] = []
    thin_marks = 0
    cap_gaps = 0
    for k in form_ks:
        pos = month_ends[k]
        window = panel.iloc[pos - int(lookback_days) + 1: pos + 1]
        # The screen's eligibility, applied per formation: a name that does
        # not cover the window would carry a momentum measured over a
        # different, shorter period than every other row's — a two-month
        # return ranked against twelve-month returns.
        window = window.loc[:, window.notna().mean() >= _QM_MIN_COVERAGE]
        cut = window.index[-(skip_days + 1)] if skip_days else window.index[-1]
        stats = _path_stats(window, cut)
        if len(stats) < _QM_BT_MIN_MEASURED:
            thin_marks += 1
            continue
        _, leg, kept = _select(stats, momentum_pct, quality_pct)
        chosen = [symbol for symbol, _ in leg[:kept]]
        # The selection whose capital this one takes over is the one whose
        # hold ends now: the previous formation without overlap, the tranche
        # formed hold_months ago with it — the same arithmetic either way.
        prior = selections.get(k - hold_months)
        turnover = (round(1.0 - len(prior & set(chosen)) / len(chosen), 4)
                    if prior is not None else None)
        selections[k] = set(chosen)

        weights = None
        if weighting == "cap":
            weights, gaps = _cap_weights(chosen, caps, filled.iloc[pos],
                                         last_close)
            cap_gaps += gaps

        end_k = k + hold_months
        until = month_ends[end_k] if end_k < len(month_ends) else len(idx) - 1
        span = rets.iloc[pos + 1: until + 1]
        held = span[chosen]
        if drift:
            # The formation's dollars at their weights, then the shares are
            # simply held: the tranche's value is the weighted sum of each
            # position's growth, and its daily return is that curve's own
            # step. A missing day freezes the position, never deletes it.
            growth = (1.0 + held.fillna(0.0)).cumprod()
            curve = ((growth * weights).sum(axis=1) if weights is not None
                     else growth.mean(axis=1))
            tranche = curve.div(curve.shift(1).fillna(1.0)) - 1.0
        elif weights is not None:
            tranche = (held.fillna(0.0) * weights).sum(axis=1)
        else:
            tranche = held.mean(axis=1)
        tranches.append(tranche)

        def _growth(series: pd.Series) -> float:
            return round(float((1.0 + series.fillna(0.0)).prod()) - 1.0, 4)

        records.append({
            "rebalance": str(idx[pos].date()),
            "holdings": len(chosen),
            "period_return": _growth(tranche),
            "universe_return": _growth(span.mean(axis=1)),
            "spy_return": (_growth(spy.pct_change().iloc[pos + 1: until + 1])
                           if spy is not None else None),
            "turnover": turnover,
            "leaders": ", ".join(chosen[:5]),
        })
    if not tranches:
        raise EmptyDataError(
            "No rebalance date carried enough measurable history")

    # Equal weight across every tranche inside its hold each day. Without
    # overlap that is exactly one tranche; with it the walk ramps in over the
    # first hold and the mean keeps capital fully in the tranches that exist.
    strategy = pd.concat(tranches, axis=1).mean(axis=1).dropna()
    sim = strategy.index
    universe = rets.loc[sim].mean(axis=1)
    spy_daily = spy.pct_change().reindex(sim) if spy is not None else None

    frame = pd.DataFrame({
        "strategy": (1.0 + strategy.fillna(0.0)).cumprod(),
        "universe": (1.0 + universe.fillna(0.0)).cumprod(),
    })
    if spy_daily is not None:
        frame["spy"] = (1.0 + spy_daily.fillna(0.0)).cumprod()
    # Sampled weekly so the payload stays a few hundred points; the last bar
    # always survives because it is the level the as_of date names.
    sampled = frame.iloc[::5]
    if len(frame) and (sampled.empty or sampled.index[-1] != frame.index[-1]):
        sampled = pd.concat([sampled, frame.iloc[[-1]]])

    turnovers = [r["turnover"] for r in records if r["turnover"] is not None]
    return {
        "as_of": str(idx[-1].date()),
        "simulated_from": str(sim[0].date()),
        # The full daily curve, for the factor regressions the command runs
        # on top of this blob. Never forwarded to the client — the client
        # gets the weekly-sampled series instead.
        "daily": {
            "dates": [str(d.date()) for d in strategy.index],
            "strategy": [float(v) for v in strategy],
        },
        "rebalances": len(records),
        "thin_marks": thin_marks,
        "cap_gaps": cap_gaps,
        "average_holdings": round(
            sum(r["holdings"] for r in records) / len(records), 1),
        "turnover_mean": (round(sum(turnovers) / len(turnovers), 4)
                          if turnovers else None),
        "records": records,
        "series": {
            "dates": [str(d.date()) for d in sampled.index],
            **{column: [round(float(v), 4) for v in sampled[column]]
               for column in frame.columns},
        },
        "stats": {
            "strategy": _stat_block(strategy),
            "universe": _stat_block(universe),
            "spy": _stat_block(spy_daily) if spy_daily is not None else None,
        },
        "risk": {
            "worst_drawdowns": _drawdown_episodes(strategy),
            "vs_spy": _risk_vs_benchmark(strategy, spy_daily),
        },
    }


@command("/thesis/quantitative_momentum_backtest", providers=("yahoo",),
         summary="Walk-forward reconstruction of the quantitative momentum strategy")
def quantitative_momentum_backtest(index: str = "sp500", years: int = 5,
                                   lookback_days: int = 252, skip_days: int = 21,
                                   momentum_pct: float = 10.0,
                                   quality_pct: float = 50.0,
                                   hold_months: int = 3,
                                   overlap: bool = False,
                                   drift: bool = True,
                                   weighting: str = "equal",
                                   provider: Optional[str] = None) -> Result:
    """The book's construction, held ``hold_months`` months between remakes.

    Selection at each formation uses only prices available on that day; the
    first ``lookback_days`` of the span feed the first selection, so ``years``
    of prices simulate roughly ``years - 1`` of returns. The portfolio is
    remade every ``hold_months`` months — the default 3, stepped from the
    November anchor, reproduces the book's Feb / May / Aug / Nov quarters.
    ``overlap`` instead forms a new tranche every month-end and holds each
    for ``hold_months`` — Jegadeesh and Titman's overlapping portfolios — so
    capital averages the staggered selections and only the expiring slice
    trades at a time. ``weighting`` sizes each formation's buys — ``equal``
    is the book's construction, ``cap`` sizes by market value, with today's
    caps walked back along each name's price path. ``drift`` (the default)
    buys those weights at formation and then holds the shares, so winners
    drift to larger weights until the next trade — what a monthly or
    quarterly rebalancer actually owns; ``drift=False`` resets to the
    formation weights daily, the academic construction. The
    rows are the formation log; the equity curves and
    summary statistics ride in ``extra``, and so does the walk graded against
    the academy's yardsticks — the daily excess returns regressed on Ken
    French's published factors as CAPM, Fama-French three-factor and Carhart
    four-factor loadings in ``extra.factor_models``. The factor feed is
    context, never the walk: if it cannot be fetched the backtest still
    answers, with a warning in its place.
    """
    src = resolve_provider(provider, ("yahoo",))
    index = str(index).strip().lower()
    years = max(2, min(int(years), 10))
    lookback_days = max(120, min(int(lookback_days), 756))
    skip_days = max(0, min(int(skip_days), 63))
    momentum_pct = max(2.0, min(float(momentum_pct), 50.0))
    quality_pct = max(10.0, min(float(quality_pct), 100.0))
    hold_months = max(1, min(int(hold_months), 12))
    overlap = bool(overlap)
    drift = bool(drift)
    weighting = ("cap" if str(weighting).strip().lower()
                 in ("cap", "market_cap", "mcap") else "equal")

    built = _strategy_backtest(index, years, lookback_days, skip_days,
                               momentum_pct, quality_pct, hold_months, overlap,
                               drift, weighting)
    warnings = [_QM_BACKTEST_WARNING]
    factor_models: Optional[Dict[str, Any]] = None
    try:
        factor_models = _factor_models(built["daily"])
    except Exception as exc:  # noqa: BLE001 - the grading is context, never the walk
        warnings.append(
            "Factor regressions unavailable this run ({}). The walk itself "
            "is unaffected.".format(exc))
    params = {"index": index, "years": years, "lookback_days": lookback_days,
              "skip_days": skip_days, "momentum_pct": momentum_pct,
              "quality_pct": quality_pct, "hold_months": hold_months,
              "overlap": overlap, "drift": drift, "weighting": weighting}
    return Result(
        built["records"],
        provider=src,
        warnings=warnings,
        extra={"as_of": built["as_of"], "universe": index, "gate": params,
               "simulated_from": built["simulated_from"],
               "rebalances": built["rebalances"],
               "thin_marks": built["thin_marks"],
               "cap_gaps": built["cap_gaps"],
               "average_holdings": built["average_holdings"],
               "turnover_mean": built["turnover_mean"],
               "series": built["series"], "stats": built["stats"],
               "risk": built["risk"],
               "factor_models": factor_models},
    )
