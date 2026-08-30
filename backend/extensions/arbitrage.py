"""Relative-value scans where the relationship is a legal fact, not a fitted one.

The pair funnel next door admits a pair when a filing says two businesses are
related, then asks the prices whether the relationship shows. The funnels here
start one step stronger: the two legs are claims on the *same* company —
share classes of one issuer — so the economic relationship is chartered rather
than inferred, and the only question left is what the market charges for the
differences that remain (votes, liquidity, index membership).

That strength is also the trap, and every scan in this module frames it the
same way: a class premium has no arbitrage mechanism forcing it closed. Almost
no dual-class structure carries a conversion right the public side can
exercise, so a "stretched" premium is a fact about supply and demand for
control and liquidity, not a mispricing with a deadline. The scans therefore
measure each pair against *its own history* — the premium the market has
usually charged — never against a theoretical parity of zero, and they emit
attention candidates, not trades.

The universe is a curated table rather than a discovery pass because dual
listings are few, stable, and not discoverable from prices: nothing in two
price series says the legs share a charter. A table entry that delists simply
stops pricing and is reported as unpriced, so staleness degrades loudly.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

import numpy as np
import pandas as pd

from ..core.errors import EmptyDataError
from ..core.models import Result
from ..core.registry import command, resolve_provider
from ..core.utils import norm_symbols
from ..thesis import pairs, sources
from .thesis_propagation import _clamp

_ATTENTION_ONLY = (
    "A class premium away from its history is a queue of spreads to explain, "
    "not a convergence trade. No public conversion right forces these legs "
    "together; borrow cost, index flows and control events live outside this "
    "data; and a premium that re-rates for a reason looks exactly like one "
    "that has dislocated. Read the note on each pair — some classes differ in "
    "more than votes — before treating any spread as one that will close."
)

#: Approximate trading days per calendar year, matching the pair funnel.
_CALENDAR_DAYS_PER_YEAR = 365

#: Dual-class US listings of one issuer, with the economic parity between the
#: legs (how many B-leg shares one A-leg share equals) and what actually
#: differs between the classes. The premium is measured as A over parity×B and
#: judged against its own history, so parity only anchors the sign convention;
#: a wrong regime is what the z-score is for. ``caveat`` marks pairs whose
#: classes differ economically (dividends), where "same claim" is not true.
_SHARE_CLASSES: Tuple[Dict[str, Any], ...] = (
    {"a": "GOOGL", "b": "GOOG", "issuer": "Alphabet", "parity": 1.0,
     "note": "Class A, one vote — Class C, no vote"},
    {"a": "BRK-A", "b": "BRK-B", "issuer": "Berkshire Hathaway", "parity": 1500.0,
     "note": "one A converts (one way) into 1,500 B; B carries 1/10,000 of a vote"},
    {"a": "NWSA", "b": "NWS", "issuer": "News Corp", "parity": 1.0,
     "note": "Class A, no vote — Class B, one vote"},
    {"a": "FOXA", "b": "FOX", "issuer": "Fox", "parity": 1.0,
     "note": "Class A, no vote — Class B, one vote"},
    {"a": "ZG", "b": "Z", "issuer": "Zillow", "parity": 1.0,
     "note": "Class A, one vote — Class C, no vote"},
    {"a": "UAA", "b": "UA", "issuer": "Under Armour", "parity": 1.0,
     "note": "Class A, one vote — Class C, no vote"},
    {"a": "LEN", "b": "LEN-B", "issuer": "Lennar", "parity": 1.0,
     "note": "Class A, one vote — Class B, ten votes and a far thinner float"},
    {"a": "BF-A", "b": "BF-B", "issuer": "Brown-Forman", "parity": 1.0,
     "note": "Class A, one vote — Class B, no vote"},
    {"a": "HEI", "b": "HEI-A", "issuer": "Heico", "parity": 1.0,
     "note": "Common, one vote — Class A, 1/10 vote"},
    {"a": "MOG-A", "b": "MOG-B", "issuer": "Moog", "parity": 1.0,
     "note": "Class A elects a board minority; Class B, thinner, elects the rest"},
    {"a": "WSO", "b": "WSO-B", "issuer": "Watsco", "parity": 1.0,
     "note": "Common, one vote — Class B, ten votes, thin float"},
    {"a": "GEF", "b": "GEF-B", "issuer": "Greif", "parity": 1.0,
     "note": "Class A, no vote — Class B, voting", "caveat": "dividend rights differ by charter, so the legs are not the same economic claim"},
    {"a": "BIO", "b": "BIO-B", "issuer": "Bio-Rad Laboratories", "parity": 1.0,
     "note": "Class A, one vote — Class B, ten votes, thin float"},
    {"a": "UHAL", "b": "UHAL-B", "issuer": "U-Haul", "parity": 1.0,
     "note": "voting common — non-voting Series N", "caveat": "the board has paid distributions on the non-voting series it did not pay on the voting one"},
    {"a": "CWEN-A", "b": "CWEN", "issuer": "Clearway Energy", "parity": 1.0,
     "note": "Class A, one vote — Class C, 1/100 vote"},
    {"a": "TAP-A", "b": "TAP", "issuer": "Molson Coors", "parity": 1.0,
     "note": "Class A, voting, very thin — Class B, the liquid line"},
    {"a": "CENT", "b": "CENTA", "issuer": "Central Garden & Pet", "parity": 1.0,
     "note": "common, one vote — Class A, no vote"},
    {"a": "RUSHA", "b": "RUSHB", "issuer": "Rush Enterprises", "parity": 1.0,
     "note": "Class A, 1/20 vote — Class B, one vote"},
    {"a": "LILA", "b": "LILAK", "issuer": "Liberty Latin America", "parity": 1.0,
     "note": "Class A, one vote — Class C, no vote"},
    {"a": "LBRDA", "b": "LBRDK", "issuer": "Liberty Broadband", "parity": 1.0,
     "note": "Class A, one vote — Class C, no vote"},
    {"a": "FWONA", "b": "FWONK", "issuer": "Liberty Media Formula One", "parity": 1.0,
     "note": "Series A, one vote — Series C, no vote"},
    {"a": "BATRA", "b": "BATRK", "issuer": "Atlanta Braves Holdings", "parity": 1.0,
     "note": "Series A, one vote — Series C, no vote"},
    {"a": "HVT", "b": "HVT-A", "issuer": "Haverty's", "parity": 1.0,
     "note": "common, one vote — Class A, ten votes, thin float"},
    {"a": "WLY", "b": "WLYB", "issuer": "John Wiley & Sons", "parity": 1.0,
     "note": "Class A, limited board vote — Class B, the control line, very thin"},
)


def _selected(symbols: Optional[str]) -> List[Dict[str, Any]]:
    """The table, or the pairs a named symbol touches. ``BRK`` finds ``BRK-A``."""
    text = str(symbols or "").strip()
    if not text:
        return list(_SHARE_CLASSES)
    try:
        named = set(norm_symbols(text, limit=50))
    except ValueError:
        return list(_SHARE_CLASSES)
    kept = [entry for entry in _SHARE_CLASSES
            if {entry["a"], entry["b"],
                entry["a"].split("-")[0], entry["b"].split("-")[0]} & named]
    if not kept:
        raise EmptyDataError(
            "None of {} is a share class this scan knows. It watches: {}".format(
                ", ".join(sorted(named)),
                ", ".join(sorted(e["a"] for e in _SHARE_CLASSES))))
    return kept


def premium_stats(a: pd.Series, b: pd.Series, parity: float,
                  recent_days: int = 63, min_obs: int = 250,
                  z_threshold: float = 2.0) -> Optional[Dict[str, Any]]:
    """The class premium against its own history, read out-of-sample.

    The spread is ``log a − log(parity·b)`` — the log of one plus the premium
    the A leg commands over economic parity with the B leg. Mean and sigma are
    estimated on the history alone and the recent window is judged against
    them, exactly as the linked-pair funnel does, so ``z_now`` is a reading
    and not a residual the fit already minimised. Unlike that funnel there is
    no hedge ratio to estimate: the charter fixes it at one, which is the
    point of scanning share classes at all.

    Returns ``None`` when the legs do not overlap for ``min_obs`` days plus a
    margin for the held-out window.
    """
    frame = pd.concat([a.rename("a"), b.rename("b")], axis=1).dropna()
    frame = frame[(frame["a"] > 0) & (frame["b"] > 0)]
    total = len(frame)
    if total < max(min_obs, recent_days + 60):
        return None
    spread = (np.log(frame["a"].to_numpy(dtype=float))
              - np.log(parity * frame["b"].to_numpy(dtype=float)))
    split = total - recent_days
    hist, recent = spread[:split], spread[split:]
    mu = float(hist.mean())
    sigma = float(hist.std(ddof=1))
    if not sigma > 0:
        return None
    z_recent = (recent - mu) / sigma
    z_now = float(z_recent[-1])
    if z_now >= z_threshold:
        state = "stretched"
    elif z_now <= -z_threshold:
        state = "compressed"
    else:
        state = "within"

    def move(leg: str) -> float:
        values = frame[leg].to_numpy(dtype=float)
        return round(float(values[-1] / values[split - 1] - 1.0), 4)

    return {
        "observations": int(total),
        "recent_days": int(recent_days),
        "premium_now": round(float(np.exp(spread[-1]) - 1.0), 4),
        "premium_typical": round(float(np.exp(mu) - 1.0), 4),
        "premium_sigma": round(sigma, 5),
        "z_now": round(z_now, 2),
        "z_recent_mean": round(float(z_recent.mean()), 2),
        "days_outside": int((np.abs(z_recent) >= z_threshold).sum()),
        # Where today's spread sits in the historical distribution — a rank,
        # which unlike the z-score does not assume the history was normal.
        "percentile": round(float((hist <= spread[-1]).mean()), 3),
        "half_life_days": pairs.half_life(pd.Series(hist)),
        "a_move": move("a"),
        "b_move": move("b"),
        "state": state,
        "as_of": str(frame.index[-1])[:10],
    }


def _score(z_now: float, half_life_days: Optional[float], recent_days: int) -> float:
    """How far the premium sits × whether it has ever pulled back.

    The linked-pair score also weighs cointegration and link strength; here
    the charter supplies both, so what is left is the size of the reading and
    the discount for a premium that historically wanders rather than reverts —
    a wandering voting premium is a regime, and a regime two sigmas out is
    just a regime.
    """
    z_term = min(abs(z_now) / 4.0, 1.0)
    if half_life_days is None:
        reversion = 0.5
    elif half_life_days <= recent_days:
        reversion = 1.0
    else:
        reversion = 0.75
    return round(z_term * reversion, 4)


def _record(rows: List[Dict[str, Any]], params: Dict[str, Any], known_on: str) -> None:
    """Log what this scan emitted, so the category can earn a measured base rate."""
    from ..thesis import memory

    structural = {"symbol", "issuer", "family", "score", "action"}
    memory.record_events(
        family=sources.SHARE_CLASS_SPREAD,
        rows=[{
            "symbol": row["symbol"],
            "known_on": known_on,
            "score": row.get("score"),
            "family": row.get("family"),
            "payload": {key: value for key, value in row.items()
                        if key not in structural and value is not None},
        } for row in rows],
        kind=sources.SHARE_CLASS_SPREAD,
        parameters=params,
    )


@command("/arbitrage/share_class_spread", providers=("yahoo",),
         summary="Dual-class listings whose class premium has left its own history")
def share_class_spread(symbols: Optional[str] = None,
                       lookback_years: int = 3,
                       recent_days: int = 63,
                       min_obs: int = 250,
                       z_threshold: float = 2.0,
                       include_within: bool = False,
                       limit: int = 20,
                       provider: Optional[str] = None) -> Result:
    """Emit share-class pairs whose premium sits away from its own history.

    Every pair is two listings of one issuer, drawn from a curated table —
    the relationship is the charter, so nothing is fitted and nothing is
    discovered. For each pair the log premium of the A leg over economic
    parity with the B leg is measured against its mean and sigma over the
    history, with the last ``recent_days`` held out, and the pairs at or
    beyond ``z_threshold`` sigmas are emitted: ``stretched`` when the A leg
    is rich to its own past, ``compressed`` when it is cheap.

    Direction-neutral by construction. The candidate row names the cheap leg
    because a convergence reading buys it, but whether the premium reverts or
    has re-rated for a reason — a control event, an index change, a buyback
    concentrated in one line — lives outside this data. Pass ``symbols`` to
    scan the pairs those tickers belong to; ``include_within`` also emits the
    pairs inside the threshold so the whole watched set is visible.
    """
    src = resolve_provider(provider, ("yahoo",))
    lookback_years = int(_clamp(lookback_years, 1, 10, 3))
    recent_days = int(_clamp(recent_days, 10, 250, 63))
    min_obs = int(_clamp(min_obs, 120, 2500, 250))
    z_threshold = _clamp(z_threshold, 0.5, 6.0, 2.0)
    limit = int(_clamp(limit, 1, 40, 20))
    include_within = bool(include_within)

    watched = _selected(symbols)
    warnings: List[str] = [_ATTENTION_ONLY]

    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=lookback_years * _CALENDAR_DAYS_PER_YEAR + 14)
    universe = sorted({leg for entry in watched for leg in (entry["a"], entry["b"])})
    panel, price_errors = pairs.close_panel(universe, str(start), str(end))
    for error in price_errors[:10]:
        warnings.append("price history: {}".format(error[:160]))
    if panel.empty:
        raise EmptyDataError(
            "No price history for any of the {} share classes watched".format(
                len(universe)))

    tested: List[Dict[str, Any]] = []
    unpriced: List[str] = []
    untestable: List[str] = []
    within = 0
    for entry in watched:
        a, b = entry["a"], entry["b"]
        label = "{}/{}".format(a, b)
        if a not in panel.columns or b not in panel.columns:
            unpriced.append(label)
            continue
        stats = premium_stats(panel[a], panel[b], float(entry["parity"]),
                              recent_days=recent_days, min_obs=min_obs,
                              z_threshold=z_threshold)
        if stats is None:
            untestable.append(label)
            continue
        if stats["state"] == "within":
            within += 1
            if not include_within:
                continue
        tested.append({"entry": entry, "stats": stats})

    pairs_tested = len(watched) - len(unpriced) - len(untestable)
    if not tested:
        raise EmptyDataError(
            "{} share-class pair(s) measured and none sits {:.1f} sigma from its "
            "own premium history: {} within the threshold, {} without a shared "
            "{}-day history, {} unpriced.".format(
                pairs_tested, z_threshold, within, len(untestable), min_obs,
                len(unpriced)))

    rows: List[Dict[str, Any]] = []
    for item in tested:
        entry, stats = item["entry"], item["stats"]
        a, b = entry["a"], entry["b"]
        # A stretched premium means the A leg is rich to its history; the
        # candidate is the cheap leg by the convergence convention, and the
        # row names both so the convention stays visible.
        rich, cheap = (a, b) if stats["z_now"] >= 0 else (b, a)
        rows.append({
            "symbol": cheap,
            "issuer": entry["issuer"],
            "family": "premium_{}".format(stats["state"]),
            "pair_with": rich,
            "classes": entry["note"],
            "caveat": entry.get("caveat"),
            "parity": entry["parity"],
            "state": stats["state"],
            "premium_now": stats["premium_now"],
            "premium_typical": stats["premium_typical"],
            "premium_sigma": stats["premium_sigma"],
            "z_now": stats["z_now"],
            "z_recent_mean": stats["z_recent_mean"],
            "days_outside": stats["days_outside"],
            "recent_days": stats["recent_days"],
            "percentile": stats["percentile"],
            "half_life_days": stats["half_life_days"],
            "observations": stats["observations"],
            "rich_leg": rich,
            "cheap_leg": cheap,
            "rich_move": stats["a_move"] if rich == a else stats["b_move"],
            "cheap_move": stats["a_move"] if cheap == a else stats["b_move"],
            "prices_as_of": stats["as_of"],
            "score": _score(stats["z_now"], stats["half_life_days"], recent_days),
            "action": "investigate",
        })
    rows.sort(key=lambda row: -row["score"])
    rows = rows[:limit]

    as_of = str(end)
    params = {"symbols": str(symbols or ""), "lookback_years": lookback_years,
              "recent_days": recent_days, "min_obs": min_obs,
              "z_threshold": z_threshold, "include_within": include_within,
              "limit": limit}
    _record(rows, params, as_of)
    return Result(
        rows,
        provider=src,
        warnings=warnings,
        extra={
            "as_of": as_of,
            "category": sources.SHARE_CLASS_SPREAD,
            "gate": params,
            "pairs_watched": len(watched),
            "pairs_tested": pairs_tested,
            "pairs_within": within,
            "pairs_unpriced": unpriced,
            "pairs_untestable": untestable,
            "pairs_flagged": sum(1 for item in tested
                                 if item["stats"]["state"] != "within"),
        },
    )
