"""Thesis-engine signal menu: insider clusters as *investigate* candidates.

Framing matters here. The 2023-2025 calibration study found that insider
cluster events are NOT a standalone buy signal: the median event underperforms
its benchmark at every horizon (~40% hit rate) and pooled means are driven by
a tiny tail of huge winners. What the gate does select is *attention* — the
only naturally rare configuration (about 7.5% of cluster windows) is two or
more officers/directors putting over $1M of personal cash in, and that is a
reason to investigate a name, never a reason to buy it. Every result row and
the command's ``extra`` say so explicitly.

Two data paths. ``/thesis/insider_clusters`` scans the SEC quarterly bulk
archive (published ~one quarter in arrears), so it surfaces *recent history*
across the whole market. ``/thesis/insider_activity`` reads one issuer's
Form 4s straight from EDGAR with no lag — the path to use when investigating
a specific name or freezing thesis evidence.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ..core.errors import EmptyDataError
from ..core.models import Result
from ..core.registry import command, resolve_provider
from ..thesis import bulk, collapse, families, fresh

#: Name-matched passive managers whose filings are mechanical, not a view.
_PASSIVE = (
    "VANGUARD|BLACKROCK|STATE STREET|GEODE|FMR LLC|FIDELITY|"
    "NORTHERN TRUST|CHARLES SCHWAB|DIMENSIONAL FUND"
)

_DISCLAIMER = (
    "Insider clusters are an attention signal, not an alpha signal: in the "
    "2023-2025 calibration the median cluster event underperformed its "
    "benchmark at every horizon. A cluster is a reason to investigate, "
    "never a reason to buy."
)


def _economic_buys(quarters: int) -> pd.DataFrame:
    """Collapsed open-market purchases from the newest published quarters."""
    published: List[pd.DataFrame] = []
    for year, q in reversed(bulk.available_quarters(start_year=2022)):
        if len(published) >= quarters:
            break
        try:
            published.append(bulk.quarter(year, q))
        except EmptyDataError:
            continue  # the newest one or two are normally unpublished
    if not published:
        raise EmptyDataError("No published Form 345 quarters available")

    raw = pd.concat(published, ignore_index=True)
    buys = raw[
        (raw.code == "P")
        & (raw.acq_disp == "A")
        & (raw.shares > 0)
        & (raw.price > 0)
        & (raw.doc_type.isin(["4", "4/A"]))
        & (~raw.auto_vehicle)
    ]
    trades = collapse.economic_trades(buys)
    passive = trades.owner_name.str.upper().str.contains(_PASSIVE, na=False, regex=True)
    # Issuers without a real ticker (private funds, non-listed classes) file
    # Form 4s too; the archive spells the blank as "NONE" or "N/A".
    unlisted = trades.symbol.isin(["", "NONE", "N/A", "NA"])
    return trades[~passive & ~unlisted]


def _norm_cik(cik: Any) -> str:
    return str(cik).lstrip("0") or "0"


@command("/thesis/insider_clusters", providers=("sec",),
         summary="Insider buying clusters worth investigating (attention, not alpha)")
def insider_clusters(min_officers: int = 2, min_officer_value: float = 1_000_000,
                     window_days: int = 90, quarters: int = 2, fresh_days: int = 0,
                     symbol: Optional[str] = None, limit: int = 50,
                     provider: Optional[str] = None) -> Result:
    """Scan for issuers where several officers or directors bought stock with
    their own cash inside one window — or where a 10% holder with board
    representation did the same (the ``family`` column says which fired).

    Defaults are the calibrated gate (>=2 officer/director buyers, >$1M
    combined — about 7.5% of cluster windows in 2023-2025). Windows are keyed
    on FILING date, the day the market could first know. The bulk archive lags
    ~one quarter; pass ``fresh_days`` (business days, up to 30) to also sweep
    the EDGAR daily index for the ~500 largest issuers — the first sweep
    fetches ~100 filings per day swept and is slow, after which every filing
    is cached. ``score`` scales officer value against the calibration's p95
    single buy ($2.7M), purely for sorting."""
    src = resolve_provider(provider, ("sec",))
    quarters = max(1, min(int(quarters), 8))
    window_days = max(7, min(int(window_days), 365))
    fresh_days = max(0, min(int(fresh_days), 30))

    trades = _economic_buys(quarters)
    warnings = [_DISCLAIMER]

    if fresh_days:
        try:
            swept = fresh.sweep(fresh.top_universe_ciks(500), days=fresh_days)
            fresh_buys = swept[
                (swept.code == "P") & (swept.acq_disp == "A")
                & (swept.shares > 0) & (swept.price > 0)
                & (swept.doc_type.isin(["4", "4/A"])) & (~swept.auto_vehicle)
            ]
            if len(fresh_buys):
                fresh_trades = collapse.economic_trades(fresh_buys)
                passive = fresh_trades.owner_name.str.upper().str.contains(
                    _PASSIVE, na=False, regex=True)
                fresh_trades = fresh_trades[~passive]
                # Bulk wins the seam: a filing present in both counts once.
                fresh_trades = fresh_trades[~fresh_trades.accession.isin(set(trades.accession))]
                trades = pd.concat([trades, fresh_trades], ignore_index=True)
        except (EmptyDataError, Exception) as exc:  # noqa: BLE001
            warnings.append("fresh sweep unavailable ({}); bulk only".format(
                str(exc)[:80]))

    # Bulk pads CIKs, the fresh parser strips them — one spelling or the
    # cluster grouping splits an issuer across sources.
    trades = trades.assign(issuer_cik=trades.issuer_cik.map(_norm_cik),
                           owner_cik=trades.owner_cik.map(_norm_cik))

    if symbol:
        trades = trades[trades.symbol == str(symbol).strip().upper()]
        if trades.empty:
            raise EmptyDataError("No open-market insider buys for {}".format(symbol))

    trades = trades.sort_values(["issuer_cik", "filing_date"])
    rows: List[Dict[str, Any]] = []
    for issuer_cik, block in trades.groupby("issuer_cik", sort=False):
        # Board representation is a property of the (entity, issuer) pair —
        # resolve once per issuer, not once per window.
        entity_links: Dict[str, str] = {}
        for entity in block[block.is_ten_pct & ~(block.is_officer | block.is_director)
                            ].owner_cik.unique():
            try:
                linked, names = families.board_link(entity, issuer_cik)
            except (EmptyDataError, Exception):  # noqa: BLE001 - soft miss
                break
            if linked:
                entity_links[entity] = ", ".join(names)

        filed = block.filing_date.values
        best: Optional[Dict[str, Any]] = None
        for i in range(len(block)):
            lo = filed[i] - np.timedelta64(window_days, "D")
            win = block[(block.filing_date > lo) & (block.filing_date <= filed[i])]
            officers = win[win.is_officer | win.is_director]
            n_off = int(officers.owner_cik.nunique())
            off_value = float(officers.value_usd.sum())
            backed = win[win.owner_cik.isin(entity_links)]
            backed_value = float(backed.value_usd.sum())

            officer_fired = n_off >= int(min_officers) and off_value >= float(min_officer_value)
            backed_fired = backed_value >= float(min_officer_value)
            if not officer_fired and not backed_fired:
                continue

            titles = officers.title.str.upper()
            family = ("both" if officer_fired and backed_fired
                      else "officer_conviction" if officer_fired
                      else "board_backed_strategic")
            cand = {
                "symbol": block.symbol.iloc[i],
                "issuer": block.issuer_name.iloc[i],
                "family": family,
                "last_filing": str(pd.Timestamp(filed[i]).date()),
                "officer_buyers": n_off,
                "total_buyers": int(win.owner_cik.nunique()),
                "officer_value": round(off_value, 0),
                "board_backed_value": round(backed_value, 0),
                "board_backed_via": "; ".join(
                    sorted({entity_links[c] for c in backed.owner_cik.unique()})) or None,
                "total_value": round(float(win.value_usd.sum()), 0),
                "has_ceo_cfo": bool(titles.str.contains(
                    "CHIEF EXECUTIVE|CEO|CHIEF FINANCIAL|CFO", na=False).any()),
                "buyers": "; ".join(sorted(
                    officers.owner_name.unique().tolist()
                    + backed.owner_name.unique().tolist())[:6]),
                "score": round(float(
                    np.log1p((off_value + backed_value) / 2_700_000)
                    * max(n_off, 1)), 2),
                "action": "investigate",
            }
            if best is None or (cand["officer_value"] + cand["board_backed_value"]
                                > best["officer_value"] + best["board_backed_value"]):
                best = cand
        if best is not None:
            rows.append(best)

    if not rows:
        raise EmptyDataError(
            "No clusters met the gate (>= {} officers or board-backed holder, "
            ">= ${:,.0f})".format(min_officers, float(min_officer_value))
        )
    rows.sort(key=lambda r: (r["last_filing"], r["score"]), reverse=True)

    # Everything is recorded, then studied, then learned from — every gated
    # cluster lands in the signal log (idempotently) so base rates accumulate.
    # Each row carries its own family: pooling officer_conviction with
    # board_backed_strategic would hand the report a single average and hide
    # the exact distinction the funnel went to the trouble of drawing.
    from ..thesis import memory
    memory.record_events(
        family="insider_cluster",
        rows=[{"symbol": r["symbol"], "known_on": r["last_filing"],
               "score": r["score"], "family": r["family"],
               "payload": {k: r[k] for k in ("family", "officer_buyers",
                                             "officer_value", "board_backed_value",
                                             "board_backed_via", "buyers",
                                             "has_ceo_cfo")}}
              for r in rows],
        kind="insider_clusters",
        parameters={"quarters": quarters, "fresh_days": fresh_days,
                    "min_officers": int(min_officers),
                    "min_officer_value": float(min_officer_value),
                    "window_days": window_days, "symbol": symbol},
    )

    return Result(
        rows[: max(1, min(int(limit), 500))],
        provider=src,
        warnings=warnings,
        extra={
            "gate": {"min_officers": int(min_officers),
                     "min_officer_value": float(min_officer_value),
                     "window_days": window_days, "fresh_days": fresh_days},
            "note": "bulk archive lags ~1 quarter; /thesis/insider_activity gives "
                    "one symbol's fresh view straight from EDGAR",
        },
    )


@command("/thesis/insider_activity", providers=("sec",),
         summary="One issuer's recent insider buys and sells, collapsed to economic trades")
def insider_activity(symbol: str, days: int = 180,
                     provider: Optional[str] = None) -> Result:
    """Fresh Form 4 activity for one company, straight from EDGAR — no bulk
    lag. Rows are *economic trades* (multi-tranche fills, affiliate
    double-filings and multi-day programs already collapsed), open-market
    purchases and sales only (codes P and S). ``role`` distinguishes officers
    and directors from 10% holders — a strategic holder adding is a different
    signal from management conviction, and neither is a buy signal on its own.
    """
    src = resolve_provider(provider, ("sec",))
    days = max(7, min(int(days), 720))
    raw = fresh.issuer_trades(symbol, days=days)

    active = raw[(raw.code.isin(["P", "S"])) & (raw.shares > 0) & (raw.price > 0)
                 & (~raw.auto_vehicle)]
    if active.empty:
        raise EmptyDataError(
            "No open-market insider trades for {} in the last {} days".format(symbol, days)
        )
    trades = collapse.economic_trades(active)

    # A 10% entity with someone on this issuer's board is buying with
    # information rights — a different family from a passive threshold filer.
    # Resolved from the market-wide filing graph; the fresh rows are passed so
    # a directorship filed after the newest bulk quarter still counts.
    issuer_cik = str(raw.issuer_cik.iloc[0])
    board_backed: Dict[str, List[str]] = {}
    for entity_cik in trades[trades.is_ten_pct & ~(trades.is_officer | trades.is_director)
                             ].owner_cik.unique():
        try:
            linked, names = families.board_link(entity_cik, issuer_cik, extra_relations=raw)
        except EmptyDataError:
            break  # no relation table available; label plainly rather than fail
        if linked:
            board_backed[str(entity_cik)] = names

    def role_of(row: Any) -> str:
        if row.is_officer:
            return "officer: {}".format(row.title) if row.title else "officer"
        if row.is_director:
            return "director"
        if row.is_ten_pct:
            names = board_backed.get(str(row.owner_cik))
            if names:
                return "10% holder (board seat: {})".format(", ".join(names))
            return "10% holder"
        return "other"

    rows = [{
        "trade_date": str(pd.Timestamp(r.trans_date).date()),
        "filed": str(pd.Timestamp(r.filing_date).date()) if pd.notna(r.filing_date) else None,
        "owner": r.owner_name,
        "role": role_of(r),
        "side": "buy" if r.code == "P" else "sell",
        "shares": round(float(r.shares), 0),
        "price": round(float(r.price), 4),
        "value": round(float(r.value_usd), 0),
        "on_10b5_1_plan": r.aff10b5one,
        "program_legs": int(getattr(r, "program_legs", 1) or 1),
    } for r in trades.itertuples()]
    rows.sort(key=lambda x: x["trade_date"], reverse=True)

    buys = sum(r["value"] for r in rows if r["side"] == "buy")
    sells = sum(r["value"] for r in rows if r["side"] == "sell")
    officer_buyers = trades[(trades.code == "P") & (trades.is_officer | trades.is_director)]
    board_buys = trades[(trades.code == "P") & trades.owner_cik.astype(str).isin(board_backed)]
    return Result(
        rows,
        provider=src,
        warnings=[_DISCLAIMER],
        extra={
            "symbol": str(symbol).upper(),
            "window_days": days,
            "buy_value": round(buys, 0),
            "sell_value": round(sells, 0),
            "distinct_officer_buyers": int(officer_buyers.owner_cik.nunique()),
            "board_backed_strategic_value": round(float(board_buys.value_usd.sum()), 0),
            "meets_calibrated_gate": bool(
                officer_buyers.owner_cik.nunique() >= 2
                and float(officer_buyers.value_usd.sum()) > 1_000_000
            ),
        },
    )


@command("/thesis/watched_funds", providers=("sec",),
         summary="The 13F watchlist: slug, label and category of every watched fund")
def watched_funds(provider: Optional[str] = None) -> Result:
    """The roster behind the watched-fund commands, one row per fund.

    ``slug`` is what /thesis/fund_holdings takes as ``fund`` and what
    /thesis/notable_holders and /thesis/fund_collective take in ``funds``;
    ``kind`` is the watchlist category. A pure registry read — no network,
    no cache — so a UI can build a picker from it on every page load.
    """
    from ..thesis import holders

    src = resolve_provider(provider, ("sec",))
    order = {kind: n for n, kind in enumerate(holders.KINDS)}
    rows = [{"slug": slug, "fund": meta["label"], "kind": meta["kind"]}
            for slug, meta in holders.WATCHLIST.items()]
    rows.sort(key=lambda r: (order[r["kind"]], r["fund"].casefold()))
    return Result(rows, provider=src, extra={"kinds": list(holders.KINDS)})


@command("/thesis/notable_holders", providers=("sec",),
         summary="Which watched funds hold a symbol (13F, filer-side)")
def notable_holders(symbol: str, funds: Optional[str] = None,
                    kind: Optional[str] = None,
                    provider: Optional[str] = None) -> Result:
    """Scan the newest 13F of every watched fund for a position in ``symbol``.

    This is the filer-side view an issuer's own filings cannot give: 13F-HRs
    are filed under the institution's CIK, so "who holds this" has to be
    answered fund by fund. A row with ``holds: false`` is a real answer, and
    a fund with no 13F filer at all (several sovereigns) says so. Mind the
    lag: a 13F is a quarterly snapshot filed up to 45 days after quarter end,
    and sub-$100M managers do not file. Narrow the scan with ``kind`` (one
    watchlist category: quant, value, trend, growth, macro, activist,
    sovereign) or ``funds`` (comma-separated slugs, overrides ``kind``); see
    the extra for the full watchlist."""
    from ..thesis import holders

    src = resolve_provider(provider, ("sec",))
    wanted = ([f.strip().lower() for f in funds.split(",")] if funds
              else holders.slugs_for(kind) if kind else None)
    rows = holders.who_holds(symbol, funds=wanted)
    return Result(
        rows,
        provider=src,
        warnings=[
            "13F data is a lagged quarterly snapshot (up to 45 days stale) of long "
            "US-listed positions only. Absence of a filing is not absence of a "
            "position: ADIA, QIA and KIA have no 13F filer at all."
        ],
        extra={"symbol": str(symbol).upper(),
               "watchlist": {k: v["label"] for k, v in holders.WATCHLIST.items()}},
    )


@command("/thesis/fund_holdings", providers=("sec",),
         summary="A watched fund's latest 13F positions, largest first")
def fund_holdings(fund: str, limit: int = 25,
                  provider: Optional[str] = None) -> Result:
    """The newest reported US equity book of one watched fund. ``fund`` is a
    watchlist slug — see /thesis/fund_collective's extra or
    holders.WATCHLIST for the full roster (quant, value, trend, growth,
    macro, activist and sovereign categories). Values are as filed — whole
    dollars for current filings."""
    from ..thesis import holders

    src = resolve_provider(provider, ("sec",))
    slug = str(fund).strip().lower()
    if slug not in holders.WATCHLIST:
        raise ValueError("fund must be one of {}".format(", ".join(sorted(holders.WATCHLIST))))
    meta = holders.WATCHLIST[slug]
    resolved = holders.resolve_filer(meta["query"])
    if resolved is None:
        raise EmptyDataError("{} has no 13F filer on EDGAR".format(meta["label"]))
    filing = holders.latest_13f(resolved["cik"])
    positions = sorted(filing["positions"], key=lambda p: -p["value_usd"])
    total = sum(p["value_usd"] for p in filing["positions"])
    rows = [{**p, "pct_of_book": round(100 * p["value_usd"] / total, 2) if total else None}
            for p in positions[: max(1, min(int(limit), 500))]]
    return Result(
        rows,
        provider=src,
        warnings=["A 13F reports long US-listed equities only — non-US listings, "
                  "bonds, privates and shorts are invisible."],
        extra={"fund": meta["label"], "filer": resolved["name"], "cik": filing["cik"],
               "period": filing["period"], "filed": filing["filed"],
               "reported_positions": len(filing["positions"]),
               "reported_value_usd": round(total, 0)},
    )


@command("/thesis/fund_lookup", providers=("sec",),
         summary="Any 13F filer's latest holdings, resolved from a free-text name")
def fund_lookup(query: str, limit: int = 25,
                provider: Optional[str] = None) -> Result:
    """The newest reported US equity book of any 13F filer, found by name.

    ``query`` is resolved against EDGAR's filer register ("Renaissance
    Technologies", "Bridgewater", "Appaloosa"), so any institution above the
    $100M 13F threshold is viewable — not just the thesis watchlist. Same
    caveats as the watchlist commands: a 13F is a quarterly snapshot filed up
    to 45 days after quarter end, long US-listed positions only."""
    from ..thesis import holders

    src = resolve_provider(provider, ("sec",))
    q = str(query).strip()
    if len(q) < 3:
        raise ValueError("query needs at least three characters to resolve a filer")
    resolved = holders.resolve_filer(q)
    if resolved is None:
        raise EmptyDataError("No 13F filer matches {!r} on EDGAR".format(q))
    filing = holders.latest_13f(resolved["cik"])
    positions = sorted(filing["positions"], key=lambda p: -p["value_usd"])
    total = sum(p["value_usd"] for p in filing["positions"])
    rows = [{**p, "pct_of_book": round(100 * p["value_usd"] / total, 2) if total else None}
            for p in positions[: max(1, min(int(limit), 500))]]
    return Result(
        rows,
        provider=src,
        warnings=["A 13F reports long US-listed equities only — non-US listings, "
                  "bonds, privates and shorts are invisible."],
        extra={"query": q, "filer": resolved["name"], "cik": filing["cik"],
               "period": filing["period"], "filed": filing["filed"],
               "reported_positions": len(filing["positions"]),
               "reported_value_usd": round(total, 0)},
    )


@command("/thesis/fund_collective", providers=("sec",),
         summary="The watched funds' 13F books merged into one consensus table")
def fund_collective(funds: Optional[str] = None, kind: Optional[str] = None,
                    min_funds: int = 2,
                    limit: int = 50, provider: Optional[str] = None) -> Result:
    """What the watched funds collectively own: one row per issuer, ranked by
    how many funds hold it with conviction.

    Issuers merge on the CUSIP issuer code, so share classes collapse into
    one row. ``kind`` picks one watchlist category (quant, value, trend,
    growth, macro, activist, sovereign); ``funds`` (comma-separated slugs,
    overrides ``kind``) picks an explicit set; neither means every watched
    fund. ``min_funds`` drops issuers held by fewer funds. The count that
    means something is ``conviction_holders`` — funds where the position is
    at least 1% of the book — because near-index books (Norges Bank holds
    thousands of names) inflate the raw ``funds_holding`` count. Trend/CTA
    books are futures-heavy, so their 13F shows only the equity sleeve.
    Books may span different report periods; each fund's is in the extra."""
    from ..thesis import holders

    src = resolve_provider(provider, ("sec",))
    wanted = ([f.strip().lower() for f in funds.split(",") if f.strip()]
              if funds else holders.slugs_for(kind) if kind else None)
    books, skipped = holders.collective_books(wanted)
    if not books:
        raise EmptyDataError("No watched fund's 13F could be read")
    agg = holders.aggregate_books(books, min_funds=max(1, int(min_funds)))
    rows = agg["rows"][: max(1, min(int(limit), 500))]
    warnings = [
        "13F books are lagged quarterly snapshots of long US-listed positions "
        "only. Near-index filers (Norges Bank) hold almost everything — read "
        "the conviction column (positions of at least 1% of a fund's book), "
        "not the raw holder count. ETF trusts (iShares Tr, SPDR) file many "
        "funds under one CUSIP issuer code, so such a row lumps sibling ETFs.",
    ]
    if agg["option_rows_excluded"]:
        warnings.append("{} option positions (puts/calls) were left out of the "
                        "consensus — an option row is not a long stake."
                        .format(agg["option_rows_excluded"]))
    periods = sorted({str(f["period"]) for f in agg["funds"] if f["period"]})
    if len(periods) > 1:
        stale = ["{} ({})".format(f["fund"], f["period"])
                 for f in agg["funds"] if str(f["period"]) != periods[-1]]
        warnings.append("Report periods differ — newest is {}; older books: {}."
                        .format(periods[-1], ", ".join(stale)))
    return Result(
        rows,
        provider=src,
        warnings=warnings,
        extra={
            "funds": agg["funds"],
            "skipped": skipped,
            "combined_book_value_usd": round(
                sum(f["long_value_usd"] for f in agg["funds"]), 0),
            "issuers_total": agg["issuers_total"],
            "issuers_shown": len(rows),
            "min_funds": max(1, int(min_funds)),
            "periods": periods,
            "watchlist": {k: v["label"] for k, v in holders.WATCHLIST.items()},
        },
    )


def _fund_filer(fund: Optional[str], query: Optional[str]) -> Dict[str, str]:
    """Resolve a watchlist slug (preferred) or a free-text query to a filer."""
    from ..thesis import holders

    if fund:
        slug = str(fund).strip().lower()
        if slug not in holders.WATCHLIST:
            raise ValueError("fund must be one of {}".format(
                ", ".join(sorted(holders.WATCHLIST))))
        resolved = holders.resolve_filer(holders.WATCHLIST[slug]["query"])
        if resolved is None:
            raise EmptyDataError("{} has no 13F filer on EDGAR".format(
                holders.WATCHLIST[slug]["label"]))
        return resolved
    q = str(query or "").strip()
    if len(q) < 3:
        raise ValueError(
            "pass a watchlist fund slug, or a query of at least three characters")
    resolved = holders.resolve_filer(q)
    if resolved is None:
        raise EmptyDataError("No 13F filer matches {!r} on EDGAR".format(q))
    return resolved


@command("/thesis/fund_history", providers=("sec",),
         summary="A 13F filer's book through time: quarter summaries, entries/exits, top-holding history")
def fund_history(query: Optional[str] = None, fund: Optional[str] = None,
                 quarters: int = 8, top: int = 15,
                 provider: Optional[str] = None) -> Result:
    """How one filer's reported book has evolved, quarter by quarter.

    ``fund`` is a watchlist slug (see /thesis/watched_funds); ``query``
    free-text resolves against EDGAR's filer register like /thesis/fund_lookup.
    One row per past 13F-HR (newest first): book size, entries and exits vs
    the prior quarter (compared on CUSIP issuer codes, so class switches are
    not exits), and the top holding. ``extra.top_positions`` follows the
    newest quarter's ``top`` biggest issuers back through every quarter as %
    of book. Every book read from EDGAR is recorded once into the append-only
    raw_observations store (source ``13f_book``), so history is served
    locally on later reads. Originals only — 13F-HR/A amendments are not
    folded in."""
    from ..thesis import holders

    src = resolve_provider(provider, ("sec",))
    resolved = _fund_filer(fund, query)
    books, newly, available = holders.history_13f(
        resolved["cik"], resolved["name"], quarters=quarters)
    table = holders.history_table(books, top=max(1, min(int(top), 50)))
    return Result(
        table["quarters"],
        provider=src,
        warnings=[
            "Each row is a lagged quarterly snapshot of long US-listed positions "
            "only. Entry/exit counts compare consecutive originals; positions "
            "revealed later in 13F-HR/A amendments are invisible here.",
        ],
        extra={"query": query, "filer": resolved["name"], "cik": resolved["cik"],
               "quarters_available": available,
               "newly_recorded": newly,
               "recorded_in": "raw_observations/" + holders.RECORD_SOURCE,
               "periods": table["periods"],
               "top_positions": table["matrix"]},
    )


@command("/thesis/fund_changes", providers=("sec",),
         summary="A filer's holdings changes, quarter over quarter: entries, exits, adds, trims")
def fund_changes(fund: Optional[str] = None, query: Optional[str] = None,
                 quarters: int = 4, top: int = 15,
                 provider: Optional[str] = None) -> Result:
    """What one filer actually traded between consecutive 13Fs.

    ``fund`` is a watchlist slug (see /thesis/watched_funds); ``query``
    free-text resolves any EDGAR filer instead. Each row is one issuer whose
    *share count* changed between two consecutive filings — entered, exited,
    added or trimmed — so a position that merely repriced emits nothing.
    ``quarters`` transitions are reported, newest first, the ``top`` largest
    moves of each; issuer classes aggregate on CUSIP codes so a class switch
    is a size change, not an exit. Books come from the local record when
    present (the automatic fund sweep keeps the watchlist current) and from
    EDGAR otherwise, and every EDGAR read is recorded."""
    from ..thesis import holders

    src = resolve_provider(provider, ("sec",))
    quarters = max(1, min(int(quarters), 12))
    top = max(1, min(int(top), 100))
    resolved = _fund_filer(fund, query)
    books, newly, available = holders.history_13f(
        resolved["cik"], resolved["name"], quarters=quarters + 1)
    rows: List[Dict[str, Any]] = []
    transitions: List[Dict[str, Any]] = []
    for prev, curr in zip(books, books[1:]):
        moves = holders.diff_books(prev, curr)
        transitions.append({
            "period_from": prev.get("period"), "period_to": curr.get("period"),
            "filed": curr.get("filed"), "changes": len(moves),
            "shown": min(len(moves), top),
        })
        for move in moves[:top]:
            rows.append({"period_to": curr.get("period"),
                         "period_from": prev.get("period"), **move})
    rows.reverse()          # newest transition first, like a filing feed
    transitions.reverse()
    return Result(
        rows,
        provider=src,
        warnings=[
            "Changes compare lagged quarterly snapshots of long US-listed "
            "positions only — intra-quarter round trips are invisible, and a "
            "share count that merely repriced emits no row. Originals only; "
            "13F-HR/A amendments are not folded in.",
        ],
        extra={"fund": (holders.WATCHLIST[str(fund).strip().lower()]["label"]
                        if fund else None),
               "filer": resolved["name"], "cik": resolved["cik"],
               "transitions": transitions,
               "quarters_available": available,
               "newly_recorded": newly},
    )


@command("/thesis/fund_sweep", providers=("sec",),
         summary="Check every watched fund for a newly filed 13F and record it")
def fund_sweep(status_only: bool = False,
               provider: Optional[str] = None) -> Result:
    """One pass of the automatic 13F capture, on demand.

    Checks each watched fund's EDGAR submissions index and records any 13F
    not yet in the local store — the same pass the background clock runs
    every ``fund_sweep_interval_hours``. ``status_only`` skips the network
    entirely and reports the clock's configuration plus the last completed
    pass, whoever triggered it. Rows report one fund each: ``recorded``
    means a new filing was captured just now, ``current`` that the newest
    filing was already on record."""
    from ..config import settings
    from ..thesis import fund_watch

    src = resolve_provider(provider, ("sec",))
    interval = float(settings.fund_sweep_interval_hours)
    if status_only:
        last = fund_watch.last_sweep()
        rows = [r for r in (last or {}).get("rows", [])
                if r.get("status") not in ("current",)]
        return Result(rows, provider=src, extra={
            "enabled": interval > 0, "interval_hours": interval,
            "last_run": (last or {}).get("ran_at"),
            "last_trigger": (last or {}).get("trigger"),
            "last_recorded": (last or {}).get("recorded"),
            "last_errors": (last or {}).get("errors"),
        })
    result = fund_watch.sweep_watched("manual")
    if result.get("status") != "completed":
        raise EmptyDataError(result.get("note") or "The sweep did not run")
    return Result(
        result["rows"],
        provider=src,
        extra={"enabled": interval > 0, "interval_hours": interval,
               "ran_at": result["ran_at"], "checked": result["checked"],
               "recorded": result["recorded"], "errors": result["errors"]},
    )


@command("/thesis/signal_log", providers=("sec",),
         summary="The recorded signal log: every scanner firing, with outcomes once graded")
def signal_log(family: Optional[str] = None, symbol: Optional[str] = None,
               limit: int = 100, provider: Optional[str] = None) -> Result:
    """The engine's memory, newest first. ``fwd_*`` columns are realised
    excess returns vs the event's benchmark, stamped only after each horizon
    has actually elapsed — null means "not yet knowable", never "zero"."""
    from ..database import SessionLocal
    from ..models import SignalEvent

    src = resolve_provider(provider, ("sec",))
    session = SessionLocal()
    try:
        query = session.query(SignalEvent)
        if family:
            query = query.filter(SignalEvent.family == str(family))
        if symbol:
            query = query.filter(SignalEvent.symbol == str(symbol).upper().strip())
        events = (query.order_by(SignalEvent.known_on.desc())
                  .limit(max(1, min(int(limit), 1000))).all())
        if not events:
            raise EmptyDataError("No recorded signals match")
        rows = [{
            "family": e.family, "symbol": e.symbol,
            "known_on": str(e.known_on.date()), "score": e.score,
            "fwd_1m": e.fwd_1m, "fwd_3m": e.fwd_3m,
            "fwd_6m": e.fwd_6m, "fwd_12m": e.fwd_12m,
            "benchmark": e.benchmark,
            "first_recorded": str(e.first_recorded_at.date()) if e.first_recorded_at else None,
            **{k: v for k, v in (e.payload or {}).items()
               if k in ("family", "officer_value", "board_backed_value", "buyers")},
        } for e in events]
        return Result(rows, provider=src)
    finally:
        session.close()


@command("/thesis/signal_report", providers=("sec",),
         summary="Per-family base rates from the graded signal log")
def signal_report(provider: Optional[str] = None) -> Result:
    """What each signal family has actually been worth, measured — mean and
    median excess return vs benchmark and hit rate per horizon, over every
    graded event on record. This is the study that turns recorded signals
    into learned weights; with few graded events it says so rather than
    extrapolating.

    Rows under ``thesis:*`` are the engine's own output and carry ``lift_*``:
    how far the theses it built beat the pooled record of the scanners they
    were built from. A deep dive that cannot show positive lift is an
    expensive way to restate the funnel."""
    from ..thesis import memory

    src = resolve_provider(provider, ("sec",))
    rows = memory.report()
    if not rows:
        raise EmptyDataError("The signal log is empty — run a scan first")
    return Result(
        rows, provider=src,
        warnings=["Base rates need months of graded events before they mean "
                  "anything. Grading runs via POST /api/theses/signals/grade."],
    )
