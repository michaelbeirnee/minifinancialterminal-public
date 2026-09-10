"""Filer-side 13F: what notable institutions actually hold.

13F-HR filings live under the *institution's* CIK, so an issuer's own filing
feed never contains them — asking "does a sovereign fund own MGM?" from MGM's
side is structurally unanswerable (the gap that stalled the original MGM
thesis's third leg). This module works from the filer's side instead: a
watchlist of funds whose positions are worth knowing, each resolved to its
CIK at runtime and its newest information table parsed into rows.

Honest limits, stated once here and repeated in the command output:

* A 13F reports long US-listed equity positions only, up to 45 days after
  quarter end — it is a *lagged quarterly snapshot*, never breaking news.
* Institutions below $100M in 13F securities do not file at all, and several
  big sovereigns (ADIA, QIA, KIA, GIC) have no findable 13F filer — absence
  of a filing is not absence of a position.
* Holdings name issuers by free-text name and CUSIP, not ticker; matching to
  a symbol goes through the SEC registrant name and is conservative.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from ..config import settings
from ..core.caching import TTL_FUNDAMENTAL, TTL_REFERENCE, cached
from ..core.errors import EmptyDataError
from ..core.http import fetch
from ..providers import sec

BASE = "https://www.sec.gov"

_XML_BLOCKS = re.compile(rb"<XML>(.*?)</XML>", re.DOTALL)

#: Funds whose 13F is worth watching. ``query`` is the phrase resolved against
#: EDGAR full-text search over 13F-HR filings; resolution is name-filtered so
#: a fund merely *mentioned* in someone else's filing does not match. Grouped
#: by ``kind`` (see KINDS); a category reads as one book via
#: /thesis/fund_collective?kind=<kind>. Style caveats: trend/CTA shops trade
#: mostly futures, which are not 13F securities, so their rows show only the
#: equity/ETF sleeve; Norges and GIC file near-index books.
WATCHLIST: Dict[str, Dict[str, str]] = {
    # -- quant / systematic --------------------------------------------------
    "renaissance": {"query": "Renaissance Technologies", "label": "Renaissance Technologies", "kind": "quant"},
    "twosigma": {"query": "Two Sigma Investments", "label": "Two Sigma", "kind": "quant"},
    "deshaw": {"query": "D. E. Shaw", "label": "D.E. Shaw", "kind": "quant"},
    "aqr": {"query": "AQR Capital Management", "label": "AQR", "kind": "quant"},
    "citadel": {"query": "Citadel Advisors", "label": "Citadel", "kind": "quant"},
    "millennium": {"query": "Millennium Management", "label": "Millennium", "kind": "quant"},
    # Query the LLP by full name: bare "Marshall Wace" resolves to the North
    # America L.P., a filer that went dormant in 2021.
    "marshallwace": {"query": "Marshall Wace, LLP", "label": "Marshall Wace", "kind": "quant"},
    "pdt": {"query": "PDT Partners", "label": "PDT Partners", "kind": "quant"},
    "voleon": {"query": "Voleon Capital", "label": "Voleon", "kind": "quant"},
    "squarepoint": {"query": "Squarepoint Ops", "label": "Squarepoint", "kind": "quant"},
    # -- value ---------------------------------------------------------------
    "berkshire": {"query": "Berkshire Hathaway", "label": "Berkshire Hathaway", "kind": "value"},
    "baupost": {"query": "Baupost Group", "label": "Baupost (Klarman)", "kind": "value"},
    "appaloosa": {"query": "Appaloosa", "label": "Appaloosa (Tepper)", "kind": "value"},
    "greenlight": {"query": "Greenlight Capital", "label": "Greenlight (Einhorn)", "kind": "value"},
    "oaktree": {"query": "Oaktree Capital Management", "label": "Oaktree (Marks)", "kind": "value"},
    "himalaya": {"query": "Himalaya Capital", "label": "Himalaya (Li Lu)", "kind": "value"},
    "pzena": {"query": "Pzena Investment Management", "label": "Pzena", "kind": "value"},
    "harris": {"query": "Harris Associates", "label": "Harris Associates (Oakmark)", "kind": "value"},
    "southeastern": {"query": "Southeastern Asset Management", "label": "Southeastern (Longleaf)", "kind": "value"},
    "dodgecox": {"query": "Dodge & Cox", "label": "Dodge & Cox", "kind": "value"},
    # -- trend / TA (CTAs: futures books, only the equity sleeve is visible) --
    "winton": {"query": "Winton Group", "label": "Winton", "kind": "trend"},
    "mangroup": {"query": "Man Group", "label": "Man Group (AHL)", "kind": "trend"},
    "aspect": {"query": "Aspect Capital", "label": "Aspect Capital", "kind": "trend"},
    "graham": {"query": "Graham Capital Management", "label": "Graham Capital", "kind": "trend"},
    "campbell": {"query": "Campbell & Co Investment", "label": "Campbell & Co", "kind": "trend"},
    "millburn": {"query": "Millburn Ridgefield", "label": "Millburn", "kind": "trend"},
    "crabel": {"query": "Crabel Capital", "label": "Crabel", "kind": "trend"},
    "qim": {"query": "Quantitative Investment Management", "label": "QIM", "kind": "trend"},
    "quest": {"query": "Quest Partners", "label": "Quest Partners", "kind": "trend"},
    "chesapeake": {"query": "Chesapeake Capital", "label": "Chesapeake (Jerry Parker)", "kind": "trend"},
    # -- growth / Tiger cubs -------------------------------------------------
    "tigerglobal": {"query": "Tiger Global Management", "label": "Tiger Global", "kind": "growth"},
    "lonepine": {"query": "Lone Pine Capital", "label": "Lone Pine", "kind": "growth"},
    "coatue": {"query": "Coatue Management", "label": "Coatue", "kind": "growth"},
    "viking": {"query": "Viking Global", "label": "Viking Global", "kind": "growth"},
    "maverick": {"query": "Maverick Capital", "label": "Maverick", "kind": "growth"},
    "d1": {"query": "D1 Capital Partners", "label": "D1 Capital", "kind": "growth"},
    "whalerock": {"query": "Whale Rock Capital", "label": "Whale Rock", "kind": "growth"},
    "altimeter": {"query": "Altimeter Capital", "label": "Altimeter", "kind": "growth"},
    "durable": {"query": "Durable Capital", "label": "Durable Capital", "kind": "growth"},
    "tci": {"query": "TCI Fund Management", "label": "TCI (Hohn)", "kind": "growth"},
    # -- macro ---------------------------------------------------------------
    "bridgewater": {"query": "Bridgewater Associates", "label": "Bridgewater", "kind": "macro"},
    "soros": {"query": "Soros Fund Management", "label": "Soros Fund Management", "kind": "macro"},
    "duquesne": {"query": "Duquesne Family Office", "label": "Duquesne (Druckenmiller)", "kind": "macro"},
    "tudor": {"query": "Tudor Investment", "label": "Tudor (PTJ)", "kind": "macro"},
    "moore": {"query": "Moore Capital Management", "label": "Moore (Bacon)", "kind": "macro"},
    "caxton": {"query": "Caxton Associates", "label": "Caxton", "kind": "macro"},
    "discovery": {"query": "Discovery Capital Management", "label": "Discovery (Citrone)", "kind": "macro"},
    "rokos": {"query": "Rokos Capital", "label": "Rokos", "kind": "macro"},
    "element": {"query": "Element Capital Management", "label": "Element", "kind": "macro"},
    "brevanhoward": {"query": "Brevan Howard", "label": "Brevan Howard", "kind": "macro"},
    # -- activists -----------------------------------------------------------
    "icahn": {"query": "Icahn Carl", "label": "Carl Icahn", "kind": "activist"},
    "pershing": {"query": "Pershing Square Capital", "label": "Pershing Square", "kind": "activist"},
    "corvex": {"query": "Corvex Management", "label": "Corvex (Meister)", "kind": "activist"},
    "elliott": {"query": "Elliott Investment Management", "label": "Elliott", "kind": "activist"},
    "starboard": {"query": "Starboard Value", "label": "Starboard Value", "kind": "activist"},
    "thirdpoint": {"query": "Third Point LLC", "label": "Third Point", "kind": "activist"},
    "valueact": {"query": "ValueAct", "label": "ValueAct", "kind": "activist"},
    "trian": {"query": "Trian Fund Management", "label": "Trian (Peltz)", "kind": "activist"},
    "jana": {"query": "Jana Partners", "label": "JANA Partners", "kind": "activist"},
    "sachemhead": {"query": "Sachem Head Capital", "label": "Sachem Head", "kind": "activist"},
    # -- sovereign wealth (the ones with a 13F filer; ADIA/QIA/KIA have none) --
    "pif": {"query": "Public Investment Fund", "label": "PIF (Saudi Arabia)", "kind": "sovereign"},
    "norges": {"query": "Norges Bank", "label": "Norges Bank (Norway)", "kind": "sovereign"},
    "temasek": {"query": "Temasek Holdings", "label": "Temasek (Singapore)", "kind": "sovereign"},
    "mubadala": {"query": "Mubadala Investment", "label": "Mubadala (Abu Dhabi)", "kind": "sovereign"},
    "gic": {"query": "GIC Private Limited", "label": "GIC (Singapore)", "kind": "sovereign"},
}

#: Category display order; every WATCHLIST ``kind`` appears exactly here.
KINDS: Tuple[str, ...] = ("quant", "value", "trend", "growth", "macro",
                          "activist", "sovereign")


def slugs_for(kind: str) -> List[str]:
    """Watchlist slugs of one category, in watchlist order."""
    k = str(kind).strip().lower()
    if k not in KINDS:
        raise ValueError("kind must be one of {}".format(", ".join(KINDS)))
    return [slug for slug, meta in WATCHLIST.items() if meta["kind"] == k]


def _headers() -> Dict[str, str]:
    return {"User-Agent": settings.sec_user_agent, "Accept-Encoding": "gzip, deflate"}


def _browse_filer(query: str) -> Optional[Dict[str, str]]:
    """EDGAR's company browse, which searches *filer names* directly.

    Needed because full-text search looks inside documents: querying
    "Berkshire Hathaway" over 13F-HRs matches every manager that *holds*
    Berkshire shares (the info tables name it as an issuer), and the actual
    filer drowns in those hits. The browse endpoint matches the company
    register instead.
    """
    from ..core.http import get_xml
    from ..core.http import strip_ns

    try:
        root = get_xml(
            BASE + "/cgi-bin/browse-edgar",
            params={"action": "getcompany", "company": query, "type": "13F-HR",
                    "output": "atom", "count": "10"},
            headers=_headers(), ttl=TTL_REFERENCE,
        )
    except Exception:  # noqa: BLE001 - resolution failure is a soft miss
        return None
    needle = query.upper()
    for element in root.iter():
        if strip_ns(element.tag) != "company-info":
            continue
        name = cik = None
        for child in element.iter():
            tag = strip_ns(child.tag)
            if tag == "conformed-name":
                name = (child.text or "").strip()
            elif tag == "cik":
                cik = (child.text or "").strip()
        if name and cik and needle in name.upper():
            return {"cik": str(int(cik)), "name": name}
    return None


@cached("thesis.holders.filer.v2", ttl=TTL_REFERENCE)
def resolve_filer(query: str) -> Optional[Dict[str, str]]:
    """Find a fund's filer CIK, name-filtered so mentions don't match.

    Two routes: full-text search over 13F-HRs (finds funds whose *own*
    filings carry the name), then the company-register browse as fallback
    for funds whose name floods the document index because everyone else
    holds their shares. A fund merely mentioned in another manager's filing
    never resolves — which is why ADIA correctly resolves to nothing.
    """
    try:
        hits = sec.full_text_search('"{}"'.format(query), forms="13F-HR", limit=20)
        needle = query.upper()
        matched = hits[hits["company"].str.upper().str.contains(needle, na=False, regex=False)]
        if not matched.empty:
            top = matched.groupby("cik").size().idxmax()
            name = matched[matched.cik == top].company.iloc[0]
            return {"cik": str(top), "name": re.sub(r"\s*\(CIK.*\)$", "", name).strip()}
    except EmptyDataError:
        pass
    return _browse_filer(query)


def parse_information_table(xml_bytes: bytes) -> List[Dict[str, Any]]:
    """One 13F ``informationTable`` -> position dicts. Pure, offline-testable.

    Values are as filed — whole dollars for periods since 2023 (thousands
    before the SEC's 2023 rule change; this module only reads recent filings).
    """
    root = ET.fromstring(xml_bytes.strip())
    if root.tag.split("}")[-1] != "informationTable":
        return []
    ns = root.tag.split("}")[0].lstrip("{") if "}" in root.tag else ""

    def text(node: ET.Element, path: str) -> str:
        if ns:
            path = "/".join("{%s}%s" % (ns, part) for part in path.split("/"))
        found = node.find(path)
        return (found.text or "").strip() if found is not None and found.text else ""

    rows: List[Dict[str, Any]] = []
    for entry in root.findall("{%s}infoTable" % ns if ns else "infoTable"):
        try:
            value = float(text(entry, "value") or 0)
            shares = float(text(entry, "shrsOrPrnAmt/sshPrnamt") or 0)
        except ValueError:
            continue
        rows.append({
            "issuer": text(entry, "nameOfIssuer"),
            "class": text(entry, "titleOfClass"),
            "cusip": text(entry, "cusip"),
            "value_usd": value,
            "shares": shares,
            "put_call": text(entry, "putCall") or None,
        })
    return rows


def filings_13f(cik: str) -> List[Dict[str, str]]:
    """Every 13F-HR on a filer's recent submissions index, newest first.

    Originals only — 13F-HR/A amendments (confidential-treatment reveals,
    restatements) are not folded in, matching :func:`latest_13f`.
    """
    payload = sec.submissions(cik)
    recent = payload.get("filings", {}).get("recent", {})
    filings = [
        {"filed": recent["filingDate"][i],
         "accession": recent["accessionNumber"][i],
         "period": (recent.get("reportDate") or [""] * len(recent["form"]))[i]}
        for i in range(len(recent.get("form", [])))
        if recent["form"][i] == "13F-HR"
    ]
    if not filings:
        raise EmptyDataError("CIK {} has no 13F-HR on file".format(cik))
    return filings


@cached("thesis.holders.13f.at.v1", ttl=TTL_REFERENCE)
def thirteenf_positions(cik: str, accession: str) -> List[Dict[str, Any]]:
    """The parsed information table of one specific 13F-HR.

    The full ``.txt`` submission carries the cover page and the information
    table as separate ``<XML>`` blocks; the one whose root is
    ``informationTable`` is the holdings. A filed accession is immutable, so
    this caches at reference TTL.
    """
    body = fetch("{}/Archives/edgar/data/{}/{}.txt".format(BASE, int(cik), accession),
                 headers=_headers(), ttl=TTL_REFERENCE)
    for block in _XML_BLOCKS.findall(body):
        try:
            positions = parse_information_table(block)
        except ET.ParseError:
            continue
        if positions:
            return positions
    return []


@cached("thesis.holders.13f.v1", ttl=TTL_FUNDAMENTAL)
def latest_13f(cik: str) -> Dict[str, Any]:
    """The newest 13F-HR for a filer CIK, parsed."""
    newest = filings_13f(cik)[0]
    return {"cik": str(cik), "filed": newest["filed"], "period": newest["period"],
            "positions": thirteenf_positions(cik, newest["accession"])}


def _tokens(name: str) -> List[str]:
    return re.sub(r"[^A-Z0-9 ]", " ", str(name).upper()).split()


#: Abbreviations 13F info tables use where the register spells it out.
_STOPWORDS = {"INC", "CORP", "CO", "LTD", "PLC", "GROUP", "HOLDINGS", "INTL",
              "INTERNATIONAL", "COMPANY", "CORPORATION", "INCORPORATED", "THE",
              "NEW", "CL", "A", "B", "COM", "SHS", "ADR"}


def name_match(registrant: str, holding_name: str) -> bool:
    """Conservative match between a registrant name and a 13F issuer name.

    The distinctive tokens (everything that is not boilerplate like INC/CORP)
    of one side must all appear, in order, at the start of the other's. "MGM
    Resorts International" matches "MGM RESORTS INTL"; it does not match
    "MGM Growth Properties".
    """
    a = [t for t in _tokens(registrant) if t not in _STOPWORDS]
    b = [t for t in _tokens(holding_name) if t not in _STOPWORDS]
    if not a or not b:
        return False
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    return longer[: len(shorter)] == shorter


def who_holds(symbol: str, funds: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Which watched funds report a position in ``symbol``, one row per fund.

    Funds are always all reported — a fund with no match reports
    ``holds: False`` — because "PIF does not file MGM" is exactly as much of
    an answer as a position would be.
    """
    registrant_row = sec.company_map()
    match = registrant_row[registrant_row.symbol == str(symbol).upper().strip()]
    if match.empty:
        raise EmptyDataError("No SEC registrant for {!r}".format(symbol))
    registrant = str(match.iloc[0]["name"])

    slugs = [s for s in (funds or list(WATCHLIST)) if s in WATCHLIST]
    out: List[Dict[str, Any]] = []
    for slug in slugs:
        meta = WATCHLIST[slug]
        resolved = resolve_filer(meta["query"])
        if resolved is None:
            out.append({"fund": meta["label"], "kind": meta["kind"], "holds": None,
                        "note": "no 13F filer found under this name"})
            continue
        try:
            filing = latest_13f(resolved["cik"])
        except (EmptyDataError, Exception):  # noqa: BLE001 - report, don't fail the scan
            out.append({"fund": meta["label"], "kind": meta["kind"], "holds": None,
                        "note": "13F could not be fetched"})
            continue
        hits = [p for p in filing["positions"] if name_match(registrant, p["issuer"])]
        row: Dict[str, Any] = {
            "fund": meta["label"], "kind": meta["kind"],
            "filer": resolved["name"], "period": filing["period"],
            "filed": filing["filed"], "holds": bool(hits),
            "positions": len(filing["positions"]),
        }
        if hits:
            row["value_usd"] = round(sum(h["value_usd"] for h in hits), 0)
            row["shares"] = round(sum(h["shares"] for h in hits), 0)
        out.append(row)
    return out


def collective_books(funds: Optional[List[str]] = None
                     ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """The newest 13F book of every requested watched fund, plus the misses.

    Returns ``(books, skipped)``. Each book carries the fund's watchlist
    label/kind and the parsed positions; a fund that cannot be resolved or
    fetched lands in ``skipped`` with a note instead of failing the batch.
    """
    slugs = [s for s in (funds or list(WATCHLIST)) if s in WATCHLIST]
    books: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for slug in slugs:
        meta = WATCHLIST[slug]
        resolved = resolve_filer(meta["query"])
        if resolved is None:
            skipped.append({"fund": meta["label"],
                            "note": "no 13F filer found under this name"})
            continue
        try:
            filing = latest_13f(resolved["cik"])
        except Exception:  # noqa: BLE001 - report, don't fail the batch
            skipped.append({"fund": meta["label"], "note": "13F could not be fetched"})
            continue
        books.append({"slug": slug, "fund": meta["label"], "kind": meta["kind"],
                      "filer": resolved["name"], "period": filing["period"],
                      "filed": filing["filed"], "positions": filing["positions"]})
    return books, skipped


#: A position at or above this share of its fund's book marks a conviction
#: holder — the count that survives near-index books like Norges Bank's.
CONVICTION_PCT = 1.0


def aggregate_books(books: List[Dict[str, Any]], min_funds: int = 1
                    ) -> Dict[str, Any]:
    """Merge several funds' 13F books into one consensus table. Pure.

    Issuers are grouped by the CUSIP's first six characters (the issuer
    code), so share classes merge (GOOG/GOOGL, BRK A/B). Option rows
    (``putCall`` set) are excluded from the consensus — a put or call is not
    a long stake — and counted in ``option_rows_excluded``. A fund is a
    *conviction* holder of an issuer when the position is at least
    ``CONVICTION_PCT`` percent of that fund's long book.
    """
    issuers: Dict[str, Dict[str, Any]] = {}
    fund_rows: List[Dict[str, Any]] = []
    option_rows = 0
    for book in books:
        longs = [p for p in book["positions"] if not p.get("put_call")]
        option_rows += len(book["positions"]) - len(longs)
        total = sum(p["value_usd"] for p in longs)
        per_issuer: Dict[str, Dict[str, Any]] = {}
        for p in longs:
            code = str(p.get("cusip") or "")[:6]
            if not code:
                continue
            slot = per_issuer.setdefault(
                code, {"issuer": p["issuer"], "value": 0.0, "shares": 0.0})
            slot["value"] += p["value_usd"]
            slot["shares"] += p["shares"]
        for code, slot in per_issuer.items():
            agg = issuers.setdefault(code, {"issuer": slot["issuer"], "cusip6": code,
                                            "value": 0.0, "shares": 0.0, "holders": []})
            agg["value"] += slot["value"]
            agg["shares"] += slot["shares"]
            agg["holders"].append({
                "fund": book["fund"], "kind": book.get("kind"),
                "value": slot["value"],
                "pct_of_fund": 100 * slot["value"] / total if total else None,
            })
        fund_rows.append({"fund": book["fund"], "kind": book.get("kind"),
                          "period": book.get("period"), "filed": book.get("filed"),
                          "positions": len(book["positions"]),
                          "long_value_usd": round(total, 0)})

    rows: List[Dict[str, Any]] = []
    for agg in issuers.values():
        holders_desc = sorted(agg["holders"],
                              key=lambda h: -(h["pct_of_fund"] or 0.0))
        if len(holders_desc) < max(1, int(min_funds)):
            continue
        conviction = [h for h in holders_desc
                      if (h["pct_of_fund"] or 0.0) >= CONVICTION_PCT]
        top = holders_desc[0]
        rows.append({
            "issuer": agg["issuer"], "cusip6": agg["cusip6"],
            "funds_holding": len(holders_desc),
            "conviction_holders": len(conviction),
            "combined_value_usd": round(agg["value"], 0),
            "combined_shares": round(agg["shares"], 0),
            "top_holder": top["fund"],
            "top_pct_of_fund": (round(top["pct_of_fund"], 2)
                                if top["pct_of_fund"] is not None else None),
            "held_by": ", ".join(
                "{} ({:.1f}%)".format(h["fund"], h["pct_of_fund"])
                if h["pct_of_fund"] is not None else h["fund"]
                for h in holders_desc),
        })
    rows.sort(key=lambda r: (-r["conviction_holders"], -r["funds_holding"],
                             -r["combined_value_usd"]))
    return {"rows": rows, "funds": fund_rows,
            "issuers_total": len(issuers), "option_rows_excluded": option_rows}


#: raw_observations source tag for recorded 13F books.
RECORD_SOURCE = "13f_book"


def _record_key(cik: str) -> str:
    return "CIK" + str(int(cik))


def recorded_13f(cik: str, period: str) -> Optional[Dict[str, Any]]:
    """A previously recorded book for (filer, period), if the terminal has one."""
    from ..database import SessionLocal
    from ..models import RawObservation

    session = SessionLocal()
    try:
        row = (session.query(RawObservation)
               .filter(RawObservation.symbol == _record_key(cik),
                       RawObservation.source == RECORD_SOURCE,
                       RawObservation.as_of_date == str(period))
               .order_by(RawObservation.observed_at.desc())
               .first())
        return dict(row.payload) if row else None
    finally:
        session.close()


def record_13f(filing: Dict[str, Any], filer: str) -> bool:
    """Append one parsed book to the raw_observations store.

    A filed 13F-HR is immutable, so unlike the daily market captures this is
    once per (filer, period) — a second capture of the same period would be
    pure duplication, not a new observation. Returns True when a row was
    actually written.
    """
    if not filing.get("period") or not filing.get("positions"):
        return False
    if recorded_13f(filing["cik"], filing["period"]) is not None:
        return False
    from ..database import SessionLocal
    from ..models import RawObservation

    session = SessionLocal()
    try:
        session.add(RawObservation(
            as_of_date=str(filing["period"]), symbol=_record_key(filing["cik"]),
            source=RECORD_SOURCE, provider="sec",
            payload={"filer": filer, **filing},
        ))
        session.commit()
        return True
    finally:
        session.close()


def history_13f(cik: str, filer: str, quarters: int = 8
                ) -> Tuple[List[Dict[str, Any]], int, int]:
    """The last ``quarters`` 13F books of one filer, oldest first.

    Each book is served from the terminal's own record when present and from
    EDGAR otherwise — and every EDGAR read is recorded, so a history read
    once is owned locally from then on. Returns
    ``(books, newly_recorded, quarters_available)``.
    """
    filings = filings_13f(cik)
    books: List[Dict[str, Any]] = []
    newly = 0
    for f in filings[: max(1, min(int(quarters), 40))]:
        book = recorded_13f(cik, f["period"])
        if book is None:
            book = {"cik": str(cik), "filed": f["filed"], "period": f["period"],
                    "accession": f["accession"],
                    "positions": thirteenf_positions(cik, f["accession"])}
            if record_13f(book, filer):
                newly += 1
        books.append(book)
    books.reverse()  # oldest first, so downstream tables read left-to-right as time
    return books, newly, len(filings)


def _long_issuers(book: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Long rows of one book aggregated on CUSIP issuer codes. Pure."""
    by_code: Dict[str, Dict[str, Any]] = {}
    for p in book["positions"]:
        if p.get("put_call"):
            continue
        code = str(p.get("cusip") or "")[:6]
        if not code:
            continue
        slot = by_code.setdefault(code, {"issuer": p["issuer"],
                                         "value": 0.0, "shares": 0.0})
        slot["value"] += p["value_usd"]
        slot["shares"] += p["shares"]
    return by_code


def diff_books(prev: Dict[str, Any], curr: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Holdings changes between two books of one filer, biggest move first.

    Aggregated on CUSIP issuer codes like :func:`history_table`, so a class
    switch (GOOG for GOOGL) is a size change, not an exit-and-entry. The
    action is driven by the *share* count — a position whose share count is
    unchanged merely repriced over the quarter and is not a holdings change,
    which is why value-only moves emit no row. Pure, offline-testable.
    """
    a, b = _long_issuers(prev), _long_issuers(curr)
    total_a = sum(v["value"] for v in a.values())
    total_b = sum(v["value"] for v in b.values())
    rows: List[Dict[str, Any]] = []
    for code in set(a) | set(b):
        before, after = a.get(code), b.get(code)
        if before is None:
            action = "entered"
        elif after is None:
            action = "exited"
        elif abs(after["shares"] - before["shares"]) < 0.5:
            continue  # repriced, not traded
        else:
            action = "added" if after["shares"] > before["shares"] else "trimmed"
        rows.append({
            "issuer": (after or before)["issuer"],
            "cusip6": code,
            "action": action,
            "shares_before": round(before["shares"], 0) if before else None,
            "shares_after": round(after["shares"], 0) if after else None,
            "value_before_usd": round(before["value"], 0) if before else None,
            "value_after_usd": round(after["value"], 0) if after else None,
            "pct_of_book_before": (round(100 * before["value"] / total_a, 2)
                                   if before and total_a else None),
            "pct_of_book_after": (round(100 * after["value"] / total_b, 2)
                                  if after and total_b else None),
        })
    rows.sort(key=lambda r: -abs((r["value_after_usd"] or 0.0)
                                 - (r["value_before_usd"] or 0.0)))
    return rows


def history_table(books: List[Dict[str, Any]], top: int = 15) -> Dict[str, Any]:
    """Quarter summaries and a top-holdings matrix from a run of books. Pure.

    ``books`` is oldest-first. Entry/exit counts compare CUSIP issuer codes
    of long rows against the previous quarter, so a class switch (GOOG for
    GOOGL) is not an exit. The matrix follows the *newest* quarter's biggest
    issuers back through time as % of each quarter's long book.
    """
    per_quarter: List[Dict[str, Any]] = []
    for book in books:
        longs = [p for p in book["positions"] if not p.get("put_call")]
        total = sum(p["value_usd"] for p in longs)
        by_code: Dict[str, Dict[str, Any]] = {}
        for p in longs:
            code = str(p.get("cusip") or "")[:6]
            if not code:
                continue
            slot = by_code.setdefault(code, {"issuer": p["issuer"], "value": 0.0})
            slot["value"] += p["value_usd"]
        per_quarter.append({"period": book.get("period"), "filed": book.get("filed"),
                            "reported": len(book["positions"]),
                            "options": len(book["positions"]) - len(longs),
                            "total": total, "by_code": by_code})

    rows: List[Dict[str, Any]] = []
    for i, q in enumerate(per_quarter):
        top_code = max(q["by_code"], key=lambda c: q["by_code"][c]["value"],
                       default=None)
        rows.append({
            "period": q["period"], "filed": q["filed"],
            "reported_positions": q["reported"],
            "issuers": len(q["by_code"]),
            "long_value_usd": round(q["total"], 0),
            "top_holding": q["by_code"][top_code]["issuer"] if top_code else None,
            "top_pct_of_book": (round(100 * q["by_code"][top_code]["value"] / q["total"], 2)
                                if top_code and q["total"] else None),
            "new_positions": (len(set(q["by_code"]) - set(per_quarter[i - 1]["by_code"]))
                              if i else None),
            "closed_positions": (len(set(per_quarter[i - 1]["by_code"]) - set(q["by_code"]))
                                 if i else None),
        })
    rows.reverse()  # newest quarter first, like a filing feed

    newest = per_quarter[-1] if per_quarter else {"by_code": {}, "total": 0.0}
    top_codes = sorted(newest["by_code"],
                       key=lambda c: -newest["by_code"][c]["value"])[: max(1, int(top))]
    matrix = [{
        "issuer": newest["by_code"][code]["issuer"], "cusip6": code,
        "series": [{
            "period": q["period"],
            "pct_of_book": (round(100 * q["by_code"][code]["value"] / q["total"], 2)
                            if code in q["by_code"] and q["total"] else None),
            "value_usd": (round(q["by_code"][code]["value"], 0)
                          if code in q["by_code"] else None),
        } for q in per_quarter],
    } for code in top_codes]
    return {"quarters": rows, "matrix": matrix,
            "periods": [q["period"] for q in per_quarter]}
