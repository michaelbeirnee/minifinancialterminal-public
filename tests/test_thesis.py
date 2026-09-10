"""Thesis spine: falsifier evaluation, offline.

A stub command is registered directly in the registry so no network is
involved; it is removed again on teardown so no other test sees it.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from backend.core.registry import REGISTRY, command
from backend.models import Thesis, ThesisCheck
from backend.thesis import spine
from backend.core.models import Result

STUB = "/teststub/series"


@pytest.fixture()
def stub_command():
    payload = {"rows": [{"close": 10.0}, {"close": 12.5}, {"close": None}]}

    @command(STUB, providers=("test",), summary="stub series for spine tests")
    def _stub() -> Result:  # pragma: no cover - exercised via execute()
        return Result(list(payload["rows"]), provider="test")

    yield payload
    REGISTRY.pop(STUB, None)


def make_check(**kw) -> ThesisCheck:
    base = dict(name="c", command_path=STUB, parameters={}, field="close",
                comparator="lt", threshold=5.0, status="holding")
    base.update(kw)
    return ThesisCheck(**base)


def test_extract_field_skips_trailing_nulls_and_non_numeric():
    rows = [{"close": 1.0}, {"close": "2.5"}, {"close": None}, {"other": 9}]
    assert spine.extract_field(rows, "close") == 2.5
    assert spine.extract_field(rows, "missing") is None
    assert spine.extract_field({"close": 3}, "close") == 3.0


def test_check_holds_then_breaks(stub_command):
    check = make_check(comparator="lt", threshold=5.0)
    value, status = spine.evaluate_check(check)
    assert (value, status) == (12.5, "holding")

    # Fresher data crosses the line: the falsifier fires.
    stub_command["rows"].append({"close": 4.0})
    value, status = spine.evaluate_check(check)
    assert (value, status) == (4.0, "broken")
    assert check.breached_at is not None

    # Broken is terminal even if the value recovers.
    stub_command["rows"].append({"close": 100.0})
    _, status = spine.evaluate_check(check)
    assert status == "broken"


def test_provider_error_is_not_a_breach():
    check = make_check(command_path="/no/such/command")
    _, status = spine.evaluate_check(check)
    assert status == "error"
    assert check.last_error


def test_thesis_status_derivation(stub_command):
    past = datetime.now(timezone.utc) - timedelta(days=1)
    future = datetime.now(timezone.utc) + timedelta(days=30)

    holding = make_check(comparator="lt", threshold=5.0)
    thesis = Thesis(title="t", claim="c", status="open",
                    review_by=future, checks=[holding])
    assert spine.evaluate_thesis(thesis) == "open"

    # Past its review date with every falsifier held -> supported.
    thesis.review_by = past
    assert spine.evaluate_thesis(thesis) == "supported"
    assert thesis.closed_at is not None

    # One breached falsifier breaks the thesis.
    broken = Thesis(title="t2", claim="c", status="open", review_by=future,
                    checks=[make_check(comparator="gt", threshold=1.0)])
    assert spine.evaluate_thesis(broken) == "broken"

    # Hand-closed theses are left alone.
    closed = Thesis(title="t3", claim="c", status="closed", checks=[])
    assert spine.evaluate_thesis(closed) == "closed"


FORM4_XML = b"""\n<?xml version="1.0"?>
<ownershipDocument>
  <documentType>4</documentType>
  <periodOfReport>2026-07-01</periodOfReport>
  <issuer>
    <issuerCik>0000789570</issuerCik>
    <issuerName>MGM Resorts International</issuerName>
    <issuerTradingSymbol>MGM</issuerTradingSymbol>
  </issuer>
  <reportingOwner>
    <reportingOwnerId>
      <rptOwnerCik>0001460260</rptOwnerCik>
      <rptOwnerName>Fritz Gary M</rptOwnerName>
    </reportingOwnerId>
    <reportingOwnerRelationship>
      <isOfficer>1</isOfficer>
      <officerTitle>President, Interactive</officerTitle>
    </reportingOwnerRelationship>
  </reportingOwner>
  <aff10b5One>0</aff10b5One>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-07-01</value></transactionDate>
      <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>10000</value></transactionShares>
        <transactionPricePerShare><value>32.17</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
      <postTransactionAmounts>
        <sharesOwnedFollowingTransaction><value>50000</value></sharesOwnedFollowingTransaction>
      </postTransactionAmounts>
      <ownershipNature>
        <directOrIndirectOwnership><value>D</value></directOrIndirectOwnership>
      </ownershipNature>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <transactionDate><value>2026-07-01</value></transactionDate>
      <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>500</value></transactionShares>
        <transactionPricePerShare><value>32.20</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
      <ownershipNature>
        <directOrIndirectOwnership><value>I</value></directOrIndirectOwnership>
        <natureOfOwnership><value>By 401(k) plan</value></natureOfOwnership>
      </ownershipNature>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
</ownershipDocument>"""


def test_form4_parser_offline():
    from backend.thesis.fresh import parse_ownership_xml

    # Leading whitespace before the XML declaration must not break parsing —
    # the <XML> wrapper in EDGAR full submissions always leaves a newline.
    rows = parse_ownership_xml(FORM4_XML, "0000789570-26-000067", "2026-07-02")
    assert len(rows) == 2

    real, auto = rows
    assert real["symbol"] == "MGM"
    assert real["owner_name"] == "Fritz Gary M"
    assert real["is_officer"] and not real["is_ten_pct"]
    assert real["code"] == "P" and real["acq_disp"] == "A"
    assert real["value_usd"] == pytest.approx(321700.0)
    assert real["aff10b5one"] is False
    assert real["ownership_form"] == "D"
    assert real["auto_vehicle"] is False

    # The 401(k) leg is flagged so the scanner's gate can drop it.
    assert auto["ownership_form"] == "I"
    assert auto["auto_vehicle"] is True


def test_board_link_join(monkeypatch):
    """The IAC/MGM shape: entity CEO sits on the issuer's board."""
    import pandas as pd
    from backend.thesis import families

    rel = pd.DataFrame([
        # person 42 runs entity 100 ...
        {"owner_cik": "42", "owner_name": "LEVIN JOSEPH", "issuer_cik": "100",
         "is_officer": True, "is_director": True},
        # ... and sits on issuer 200's board
        {"owner_cik": "42", "owner_name": "LEVIN JOSEPH", "issuer_cik": "200",
         "is_officer": False, "is_director": True},
        # noise: an unrelated director at the issuer
        {"owner_cik": "7", "owner_name": "OTHER PERSON", "issuer_cik": "200",
         "is_officer": False, "is_director": True},
    ])
    monkeypatch.setattr(families, "relations", lambda max_quarters=12: rel)

    linked, names = families.board_link("100", "200")
    assert linked and names == ["LEVIN JOSEPH"]

    # No link the other way around: issuer 100 has no director from entity 200.
    linked, names = families.board_link("200", "100")
    assert linked and names == ["LEVIN JOSEPH"]  # 42 is officer+director at 100 too

    # An entity with no people on the board resolves clean.
    linked, names = families.board_link("999", "200")
    assert not linked and names == []


def test_board_link_uses_fresh_rows(monkeypatch):
    """A directorship filed after the newest bulk quarter still counts."""
    import pandas as pd
    from backend.thesis import families

    rel = pd.DataFrame([
        {"owner_cik": "42", "owner_name": "LEVIN JOSEPH", "issuer_cik": "100",
         "is_officer": True, "is_director": False},
    ])
    monkeypatch.setattr(families, "relations", lambda max_quarters=12: rel)

    # Bulk alone finds nothing at issuer 200...
    linked, _ = families.board_link("100", "200")
    assert not linked

    # ...but the issuer's fresh Form 4 rows carry the new directorship.
    fresh_rows = pd.DataFrame([
        {"owner_cik": "0000000042", "is_director": True, "issuer_cik": "200"},
    ])
    linked, names = families.board_link("100", "200", extra_relations=fresh_rows)
    assert linked and names == ["LEVIN JOSEPH"]


INFOTABLE_XML = b"""\n<?xml version="1.0"?>
<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
  <infoTable>
    <nameOfIssuer>MGM RESORTS INTL</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>552953101</cusip>
    <value>197928666</value>
    <shrsOrPrnAmt><sshPrnamt>5300000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
  </infoTable>
  <infoTable>
    <nameOfIssuer>UBER TECHNOLOGIES INC</nameOfIssuer>
    <titleOfClass>COM</titleOfClass>
    <cusip>90353T100</cusip>
    <value>5239420114</value>
    <shrsOrPrnAmt><sshPrnamt>72840541</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
    <putCall>Put</putCall>
  </infoTable>
</informationTable>"""


def test_infotable_parser_offline():
    from backend.thesis.holders import parse_information_table

    rows = parse_information_table(INFOTABLE_XML)
    assert len(rows) == 2
    mgm, uber = rows
    assert mgm["issuer"] == "MGM RESORTS INTL"
    assert mgm["value_usd"] == pytest.approx(197928666.0)
    assert mgm["shares"] == pytest.approx(5300000.0)
    assert mgm["put_call"] is None
    assert uber["put_call"] == "Put"

    # A non-infotable XML block (the 13F cover page) parses to nothing.
    assert parse_information_table(b"<edgarSubmission><x/></edgarSubmission>") == []


def test_fund_lookup_resolves_and_ranks(monkeypatch):
    """/thesis/fund_lookup: free-text filer -> latest book, largest first."""
    from backend.core.registry import execute
    from backend.thesis import holders

    monkeypatch.setattr(
        holders, "resolve_filer",
        lambda q: {"cik": "1067983", "name": "RENAISSANCE TECHNOLOGIES LLC"})
    monkeypatch.setattr(
        holders, "latest_13f",
        lambda cik: {
            "cik": cik, "filed": "2026-05-14", "period": "2026-03-31",
            "positions": [
                {"issuer": "SMALL CO", "class": "COM", "cusip": "111111111",
                 "value_usd": 1_000_000.0, "shares": 100.0, "put_call": None},
                {"issuer": "BIG CO", "class": "COM", "cusip": "222222222",
                 "value_usd": 9_000_000.0, "shares": 900.0, "put_call": None},
            ],
        })

    result = execute("/thesis/fund_lookup", query="Renaissance Technologies", limit=1)
    rows = result.to_records()
    assert len(rows) == 1
    assert rows[0]["issuer"] == "BIG CO"
    assert rows[0]["pct_of_book"] == 90.0
    assert result.extra["filer"] == "RENAISSANCE TECHNOLOGIES LLC"
    assert result.extra["reported_positions"] == 2
    assert result.extra["reported_value_usd"] == 10_000_000.0


def test_fund_lookup_rejects_unresolvable(monkeypatch):
    from backend.core.errors import EmptyDataError
    from backend.core.registry import execute
    from backend.thesis import holders

    with pytest.raises(ValueError):
        execute("/thesis/fund_lookup", query="ab")

    monkeypatch.setattr(holders, "resolve_filer", lambda q: None)
    with pytest.raises(EmptyDataError):
        execute("/thesis/fund_lookup", query="No Such Fund Anywhere")


def test_13f_name_match():
    from backend.thesis.holders import name_match

    # Register spelling vs info-table abbreviation.
    assert name_match("MGM Resorts International", "MGM RESORTS INTL")
    assert name_match("Uber Technologies, Inc.", "UBER TECHNOLOGIES INC")
    # Shared first token is not enough: distinctive tokens must all line up.
    assert not name_match("MGM Resorts International", "MGM Growth Properties")
    # Boilerplate-only names never match anything.
    assert not name_match("Inc", "CORP")


def test_collective_aggregation_offline():
    """aggregate_books: classes merge on the CUSIP issuer code, options are
    excluded, and conviction (>=1% of a fund's book) is counted per fund."""
    from backend.thesis.holders import aggregate_books

    books = [
        {"fund": "Fund A", "kind": "activist", "period": "2026-03-31",
         "filed": "2026-05-14", "positions": [
             {"issuer": "ALPHABET INC", "class": "CL A", "cusip": "02079K305",
              "value_usd": 60_000.0, "shares": 1.0, "put_call": None},
             {"issuer": "ALPHABET INC", "class": "CL C", "cusip": "02079K107",
              "value_usd": 20_000.0, "shares": 1.0, "put_call": None},
             {"issuer": "TINY CO", "class": "COM", "cusip": "111111109",
              "value_usd": 800.0, "shares": 1.0, "put_call": None},
             {"issuer": "UBER TECHNOLOGIES INC", "class": "COM", "cusip": "90353T100",
              "value_usd": 19_500.0, "shares": 1.0, "put_call": "Put"},
         ]},
        {"fund": "Fund B", "kind": "sovereign", "period": "2026-03-31",
         "filed": "2026-05-10", "positions": [
             {"issuer": "ALPHABET INC CL A", "class": "CL A", "cusip": "02079K305",
              "value_usd": 50_000.0, "shares": 2.0, "put_call": None},
             {"issuer": "TINY CO", "class": "COM", "cusip": "111111109",
              "value_usd": 50_000.0, "shares": 5.0, "put_call": None},
         ]},
    ]
    agg = aggregate_books(books, min_funds=2)

    assert agg["issuers_total"] == 2
    assert agg["option_rows_excluded"] == 1  # the Uber put is not a long
    # Fund A's long book is 80,800 — the put's value never enters the total.
    assert agg["funds"][0]["long_value_usd"] == pytest.approx(80_800.0)

    alphabet, tiny = agg["rows"]
    # Both Alphabet classes collapse into one issuer row (CUSIP root 02079K).
    assert alphabet["cusip6"] == "02079K"
    assert alphabet["funds_holding"] == 2
    assert alphabet["conviction_holders"] == 2
    assert alphabet["combined_value_usd"] == pytest.approx(130_000.0)
    assert alphabet["combined_shares"] == pytest.approx(4.0)
    assert alphabet["top_holder"] == "Fund A"
    assert alphabet["top_pct_of_fund"] == pytest.approx(99.01)
    # Tiny is under 1% of A's book but 50% of B's: one conviction holder,
    # which is why it sorts below Alphabet despite the same holder count.
    assert tiny["conviction_holders"] == 1
    assert tiny["held_by"].startswith("Fund B (50.0%)")

    # min_funds filters on the raw holder count.
    assert aggregate_books(books, min_funds=3)["rows"] == []


def test_fund_collective_command(monkeypatch):
    """/thesis/fund_collective: watched books merge; a fund with no filer is
    reported as skipped instead of failing the batch."""
    from backend.core.registry import execute
    from backend.thesis import holders

    ciks = {"Pershing Square Capital": "1336528", "Third Point LLC": "1040273"}
    monkeypatch.setattr(
        holders, "resolve_filer",
        lambda q: {"cik": ciks[q], "name": q.upper()} if q in ciks else None)
    filings = {
        "1336528": {"cik": "1336528", "filed": "2026-05-14", "period": "2026-03-31",
                    "positions": [
                        {"issuer": "SHARED CO", "class": "COM", "cusip": "333333100",
                         "value_usd": 9_000_000.0, "shares": 100.0, "put_call": None},
                        {"issuer": "ONLY PERSHING CO", "class": "COM", "cusip": "444444100",
                         "value_usd": 1_000_000.0, "shares": 10.0, "put_call": None},
                    ]},
        "1040273": {"cik": "1040273", "filed": "2026-05-01", "period": "2026-03-31",
                    "positions": [
                        {"issuer": "SHARED CO COM", "class": "COM", "cusip": "333333100",
                         "value_usd": 1_000_000.0, "shares": 10.0, "put_call": None},
                    ]},
    }
    monkeypatch.setattr(holders, "latest_13f", lambda cik: filings[cik])

    result = execute("/thesis/fund_collective",
                     funds="pershing,thirdpoint,pif", min_funds=2)
    rows = result.to_records()
    assert len(rows) == 1
    assert rows[0]["issuer"] == "SHARED CO"
    assert rows[0]["funds_holding"] == 2
    assert rows[0]["conviction_holders"] == 2  # 90% of one book, 100% of the other
    assert result.extra["issuers_total"] == 2  # ONLY PERSHING CO fell to min_funds
    assert result.extra["combined_book_value_usd"] == 11_000_000.0
    assert result.extra["periods"] == ["2026-03-31"]
    assert [f["fund"] for f in result.extra["funds"]] == ["Pershing Square", "Third Point"]
    # PIF has no 13F filer: reported, not fatal.
    assert result.extra["skipped"] == [
        {"fund": "PIF (Saudi Arabia)", "note": "no 13F filer found under this name"}]


def test_watchlist_categories():
    """The watchlist splits into fixed categories of vetted 13F filers."""
    from backend.thesis.holders import KINDS, WATCHLIST, slugs_for

    by_kind = {k: slugs_for(k) for k in KINDS}
    assert {k: len(v) for k, v in by_kind.items()} == {
        "quant": 10, "value": 10, "trend": 10, "growth": 10, "macro": 10,
        "activist": 10, "sovereign": 5}
    # Every fund sits in exactly one category and carries the full metadata.
    assert sorted(s for v in by_kind.values() for s in v) == sorted(WATCHLIST)
    assert all({"query", "label", "kind"} <= set(m) for m in WATCHLIST.values())

    with pytest.raises(ValueError):
        slugs_for("momentum")


def test_watched_funds_command_serves_the_roster():
    """The fund picker's data source: every slug, grouped and ordered by kind."""
    from backend.extensions.thesis_signals import watched_funds
    from backend.thesis.holders import KINDS, WATCHLIST

    result = watched_funds()
    assert {r["slug"] for r in result.data} == set(WATCHLIST)
    assert result.extra["kinds"] == list(KINDS)
    # Categories arrive contiguously in display order, funds A→Z inside each.
    kinds_seen = [r["kind"] for r in result.data]
    assert kinds_seen == sorted(kinds_seen, key=list(KINDS).index)
    quant = [r["fund"] for r in result.data if r["kind"] == "quant"]
    assert quant == sorted(quant, key=str.casefold)


def test_fund_collective_kind_filter(monkeypatch):
    """kind=quant scans exactly the quant slugs; funds= overrides kind."""
    from backend.core.registry import execute
    from backend.thesis import holders

    seen = {}

    def fake_collective(funds=None):
        seen["funds"] = funds
        return ([{"slug": "renaissance", "fund": "Renaissance Technologies",
                  "kind": "quant", "filer": "RENAISSANCE TECHNOLOGIES LLC",
                  "period": "2026-06-30", "filed": "2026-08-14", "positions": [
                      {"issuer": "BIG CO", "class": "COM", "cusip": "222222100",
                       "value_usd": 5_000_000.0, "shares": 10.0, "put_call": None}]}],
                [])

    monkeypatch.setattr(holders, "collective_books", fake_collective)

    result = execute("/thesis/fund_collective", kind="quant", min_funds=1)
    assert seen["funds"] == holders.slugs_for("quant")
    assert result.to_records()[0]["issuer"] == "BIG CO"

    execute("/thesis/fund_collective", kind="quant", funds="pershing", min_funds=1)
    assert seen["funds"] == ["pershing"]  # explicit slugs beat the category

    with pytest.raises(ValueError):
        execute("/thesis/fund_collective", kind="momentum")


def _hist_book(period, positions):
    return {"cik": "990100", "filed": period, "period": period,
            "positions": positions}


def test_fund_history_table_offline():
    """history_table: entries/exits on issuer codes, classes merge, matrix
    follows the newest quarter's top issuers back through time."""
    from backend.thesis.holders import history_table

    pos = lambda cusip, v, pc=None: {"issuer": "CO " + cusip[:6], "class": "COM",  # noqa: E731
                                     "cusip": cusip, "value_usd": v, "shares": 1.0,
                                     "put_call": pc}
    books = [
        _hist_book("2025-12-31", [pos("111111109", 60.0), pos("222222109", 40.0)]),
        # B closed, C opened; a put on B is not a position coming back.
        _hist_book("2026-03-31", [pos("111111109", 50.0), pos("333333109", 50.0),
                                  pos("222222109", 25.0, "Put")]),
        # C closed, D opened; A now held in two share classes.
        _hist_book("2026-06-30", [pos("111111109", 60.0), pos("111111207", 30.0),
                                  pos("444444109", 10.0)]),
    ]
    table = history_table(books, top=2)

    newest, mid, oldest = table["quarters"]  # newest first
    assert newest["period"] == "2026-06-30"
    assert newest["issuers"] == 2  # both A classes are one issuer
    assert newest["top_holding"] == "CO 111111"
    assert newest["top_pct_of_book"] == pytest.approx(90.0)
    assert (newest["new_positions"], newest["closed_positions"]) == (1, 1)
    assert (mid["new_positions"], mid["closed_positions"]) == (1, 1)
    assert mid["reported_positions"] == 3 and mid["issuers"] == 2  # put excluded
    assert oldest["new_positions"] is None  # nothing earlier to compare against

    a_row, d_row = table["matrix"]
    assert a_row["issuer"] == "CO 111111"
    assert [s["pct_of_book"] for s in a_row["series"]] == [60.0, 50.0, 90.0]
    assert [s["pct_of_book"] for s in d_row["series"]] == [None, None, 10.0]
    assert table["periods"] == ["2025-12-31", "2026-03-31", "2026-06-30"]


def test_13f_history_records_then_serves_locally(monkeypatch):
    """history_13f: the first read fetches from EDGAR and records each book;
    the second read never asks EDGAR again."""
    from backend.thesis import holders

    monkeypatch.setattr(holders, "filings_13f", lambda cik: [
        {"filed": "2026-08-14", "accession": "acc-2", "period": "2026-06-30"},
        {"filed": "2026-05-14", "accession": "acc-1", "period": "2026-03-31"},
    ])
    calls = []

    def fake_positions(cik, accession):
        calls.append(accession)
        return [{"issuer": "ONLY CO", "class": "COM", "cusip": "555555109",
                 "value_usd": 100.0, "shares": 1.0, "put_call": None}]

    monkeypatch.setattr(holders, "thirteenf_positions", fake_positions)

    books, newly, avail = holders.history_13f("990321", "TEST FILER LLC", quarters=8)
    assert [b["period"] for b in books] == ["2026-03-31", "2026-06-30"]  # oldest first
    assert (newly, avail, len(calls)) == (2, 2, 2)

    books2, newly2, _ = holders.history_13f("990321", "TEST FILER LLC", quarters=8)
    assert newly2 == 0 and len(calls) == 2  # served from record, EDGAR untouched
    assert books2[0]["positions"] == books[0]["positions"]
    assert holders.recorded_13f("990321", "2026-06-30")["filer"] == "TEST FILER LLC"


def test_fund_history_command(monkeypatch):
    from backend.core.registry import execute
    from backend.thesis import holders

    monkeypatch.setattr(holders, "resolve_filer",
                        lambda q: {"cik": "990400", "name": "HISTORIC FUND LP"})
    monkeypatch.setattr(holders, "history_13f", lambda cik, filer, quarters=8: ([
        _hist_book("2026-03-31", [{"issuer": "A CO", "class": "COM", "cusip": "111111109",
                                   "value_usd": 100.0, "shares": 1.0, "put_call": None}]),
        _hist_book("2026-06-30", [{"issuer": "A CO", "class": "COM", "cusip": "111111109",
                                   "value_usd": 100.0, "shares": 1.0, "put_call": None}]),
    ], 1, 30))

    result = execute("/thesis/fund_history", query="Historic Fund", quarters=2)
    rows = result.to_records()
    assert [r["period"] for r in rows] == ["2026-06-30", "2026-03-31"]  # newest first
    assert result.extra["quarters_available"] == 30
    assert result.extra["newly_recorded"] == 1
    assert result.extra["top_positions"][0]["issuer"] == "A CO"

    with pytest.raises(ValueError):
        execute("/thesis/fund_history", query="ab")


def test_diff_books_reads_trades_not_repricing():
    """diff_books: share counts drive the action; repricing emits nothing."""
    from backend.thesis.holders import diff_books

    pos = lambda cusip, v, sh, pc=None: {"issuer": "CO " + cusip[:6],  # noqa: E731
                                         "class": "COM", "cusip": cusip,
                                         "value_usd": v, "shares": sh,
                                         "put_call": pc}
    prev = _hist_book("2026-03-31", [
        pos("111111109", 100.0, 10.0),   # will be trimmed
        pos("222222109", 50.0, 5.0),     # will be exited
        pos("333333109", 30.0, 3.0),     # shares unchanged, value doubles
        pos("555555109", 20.0, 2.0, "Put"),  # options never diff
    ])
    curr = _hist_book("2026-06-30", [
        pos("111111109", 40.0, 4.0),
        pos("333333109", 60.0, 3.0),
        # entered across two share classes: one issuer, summed
        pos("444444109", 70.0, 7.0), pos("444444207", 10.0, 1.0),
    ])

    moves = {m["cusip6"]: m for m in diff_books(prev, curr)}
    assert set(moves) == {"111111", "222222", "444444"}  # 333333 only repriced
    assert moves["444444"]["action"] == "entered"
    assert moves["444444"]["shares_after"] == 8.0  # both classes, one issuer
    assert moves["444444"]["value_after_usd"] == 80.0
    assert moves["222222"]["action"] == "exited"
    assert moves["222222"]["shares_after"] is None
    assert moves["111111"]["action"] == "trimmed"
    assert moves["111111"]["pct_of_book_before"] == pytest.approx(55.56, abs=0.01)
    assert moves["111111"]["pct_of_book_after"] == pytest.approx(22.22, abs=0.01)
    # Biggest move first: the $80 entry outranks the $60 trim and $50 exit.
    assert diff_books(prev, curr)[0]["cusip6"] == "444444"


def test_fund_changes_command(monkeypatch):
    from backend.core.registry import execute
    from backend.thesis import holders

    monkeypatch.setattr(holders, "resolve_filer",
                        lambda q: {"cik": "990500", "name": "TRADING FUND LP"})
    seen = {}

    def fake_history(cik, filer, quarters=8):
        seen["quarters"] = quarters
        mk = lambda v, sh: [{"issuer": "A CO", "class": "COM",  # noqa: E731
                             "cusip": "111111109", "value_usd": v, "shares": sh,
                             "put_call": None}]
        return ([_hist_book("2025-12-31", mk(100.0, 10.0)),
                 _hist_book("2026-03-31", mk(150.0, 15.0)),
                 _hist_book("2026-06-30", mk(60.0, 6.0))], 0, 12)

    monkeypatch.setattr(holders, "history_13f", fake_history)

    result = execute("/thesis/fund_changes", fund="pershing", quarters=2)
    rows = result.to_records()
    # One extra book is read so `quarters` means transitions, newest first.
    assert seen["quarters"] == 3
    assert [(r["period_to"], r["action"]) for r in rows] == [
        ("2026-06-30", "trimmed"), ("2026-03-31", "added")]
    assert result.extra["fund"] == "Pershing Square"
    assert [t["period_to"] for t in result.extra["transitions"]] == [
        "2026-06-30", "2026-03-31"]

    with pytest.raises(ValueError):
        execute("/thesis/fund_changes", fund="not-a-slug")
    with pytest.raises(ValueError):
        execute("/thesis/fund_changes", query="ab")


def test_fund_sweep_records_only_what_is_new(monkeypatch):
    """sweep_watched: first pass records, second finds everything current."""
    from backend.core.registry import execute
    from backend.thesis import fund_watch, holders

    monkeypatch.setattr(holders, "WATCHLIST", {
        "alpha": {"query": "Alpha Fund", "label": "Alpha", "kind": "quant"},
        "ghost": {"query": "Ghost Fund", "label": "Ghost", "kind": "macro"},
    })
    monkeypatch.setattr(holders, "resolve_filer",
                        lambda q: ({"cik": "990600", "name": "ALPHA FUND LP"}
                                   if "Alpha" in q else None))
    monkeypatch.setattr(holders, "filings_13f", lambda cik: [
        {"filed": "2026-08-14", "accession": "acc-9", "period": "2026-06-30"}])
    fetched = []

    def fake_positions(cik, accession):
        fetched.append(accession)
        return [{"issuer": "ONLY CO", "class": "COM", "cusip": "666666109",
                 "value_usd": 10.0, "shares": 1.0, "put_call": None}]

    monkeypatch.setattr(holders, "thirteenf_positions", fake_positions)

    first = fund_watch.sweep_watched("test")
    by_slug = {r["slug"]: r for r in first["rows"]}
    assert first["status"] == "completed" and first["recorded"] == 1
    assert by_slug["alpha"]["status"] == "recorded"
    assert by_slug["ghost"]["status"] == "unresolved"
    assert holders.recorded_13f("990600", "2026-06-30") is not None

    second = fund_watch.sweep_watched("test")
    assert second["recorded"] == 0
    assert {r["slug"]: r["status"] for r in second["rows"]}["alpha"] == "current"
    assert fetched == ["acc-9"]  # the info table downloaded exactly once

    # status_only reports the clock and the last pass without touching EDGAR.
    status = execute("/thesis/fund_sweep", status_only=True)
    assert status.extra["last_recorded"] == 0
    assert status.extra["last_trigger"] == "test"
    assert isinstance(status.extra["enabled"], bool)


class _FakeBlock:
    type = "tool_use"

    def __init__(self, payload):
        self.input = payload


class _FakeMessages:
    def __init__(self, payload):
        self._payload = payload
        self.last_kwargs = None

    def create(self, **kwargs):
        self.last_kwargs = kwargs

        class _Msg:
            content = [_FakeBlock(self._payload)]
        _Msg.content = [_FakeBlock(self._payload)]
        return _Msg()


class _FakeClient:
    def __init__(self, payload):
        self.messages = _FakeMessages(payload)


def test_triage_card_contains_only_funnel_numbers():
    from backend.thesis import sources
    from backend.thesis.triage import build_card

    row = {"symbol": "MGM", "issuer": "MGM Resorts International",
           "family": "board_backed_strategic", "officer_buyers": 0,
           "officer_value": 0, "board_backed_value": 39884552,
           "board_backed_via": "LEVIN JOSEPH", "buyers": "IAC Inc.",
           "total_buyers": 1, "has_ceo_cfo": False, "last_filing": "2025-12-09"}
    # The funnel's own numbers come from the source that emitted the row; the
    # frame around them is shared with every other source.
    detail = sources.get(sources.INSIDER_CLUSTER).detail(row)
    card = build_card(row, {"one_month": -0.05, "three_month": 0.15, "one_year": 0.25},
                      {"one_year": 0.22}, detail=detail)
    assert "39,884,552" in card and "LEVIN JOSEPH" in card
    assert "+25.0%" in card and "SPY 1y +22.0%" in card
    # No price context degrades explicitly, never silently.
    assert "price: unavailable" in build_card(row, detail=detail)
    # The frame itself knows nothing about officers.
    assert "officers=" not in build_card(row)


def test_triage_run_and_validation(monkeypatch, stub_command):
    from backend.thesis import triage

    monkeypatch.setattr(triage, "availability",
                        lambda: {"enabled": True, "reason": None})
    payload = {"candidates": [
        {"symbol": "MGM", "promote": True, "confidence": "medium",
         "reason": "board-backed accumulation",
         "legs": [
             {"claim": "Osaka opening not priced in", "source": "world_knowledge",
              "verify_with": [{"path": "regulators/sec/filing_search",
                               "params": {"query": "Osaka"}, "expect": "disclosed"},
                              {"path": "/made/up/command", "expect": "x"}],
              "if_absent": "catalyst is press speculation; kill the leg"},
             {"claim": "no if_absent given", "source": "world_knowledge",
              "verify_with": []},
         ]},
        {"symbol": "ZZZZ", "promote": True, "confidence": "high",
         "reason": "invented out of thin air"},
    ]}
    client = _FakeClient(payload)
    out = triage.run(["card1"], ["MGM"], client=client)

    # The invented symbol is dropped and reported.
    assert [c["symbol"] for c in out["candidates"]] == ["MGM"]
    assert out["dropped_invented_symbols"] == ["ZZZZ"]

    legs = out["candidates"][0]["legs"]
    # Paths are normalised; a registered command passes, a made-up one is flagged.
    osaka = legs[0]["verify_with"]
    assert osaka[0]["path"] == "/regulators/sec/filing_search"
    assert "unknown_command" not in osaka[0]
    assert osaka[1]["unknown_command"] is True
    # A world-knowledge leg without if_absent is rejected as unfalsifiable.
    assert legs[1]["rejected"].startswith("world_knowledge leg")

    # The call was a forced tool call with the anti-slop system prompt.
    kwargs = client.messages.last_kwargs
    assert kwargs["tool_choice"] == {"type": "tool", "name": "triage_result"}
    assert "Never state a number" in kwargs["system"]


class _ScriptedClient:
    """Plays a fixed sequence of responses; records every request."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.requests = []
        outer = self

        class _Messages:
            def create(self, **kwargs):
                outer.requests.append(kwargs)
                return outer._responses.pop(0)
        self.messages = _Messages()


def _tool_use(name, payload, call_id="c1"):
    block = _FakeBlock(payload)
    block.name = name
    block.id = call_id
    return block


def _msg(*blocks):
    class _M:
        content = list(blocks)
    return _M()


def test_deepdive_loop_runs_tools_then_returns_dossier(monkeypatch, stub_command):
    from backend.thesis import deepdive, triage

    monkeypatch.setattr(triage, "availability",
                        lambda: {"enabled": True, "reason": None})

    dossier = {
        "proceed": True, "confidence": "medium",
        "claim": "stub series stays above 5", "summary": "held on live data",
        "review_by_days": 90,
        "legs": [{
            "claim": "series is elevated", "verdict": "verified",
            "evidence": [{"path": "teststub/series", "params": {}},
                         {"path": "/no/such/thing", "params": {}}],
            "falsifiers": [
                {"name": "floor", "path": "teststub/series", "params": {},
                 "field": "close", "comparator": "lt", "threshold": 5.0,
                 "by_date_days": 60},
                {"name": "bad", "path": "/fake/cmd", "field": "x",
                 "comparator": "lt", "threshold": 1.0},
            ],
        }],
    }
    client = _ScriptedClient([
        _msg(_tool_use("run_command", {"path": STUB}, "t1")),
        _msg(_tool_use("deepdive_result", dossier, "t2")),
    ])
    out = deepdive.run({"symbol": "TEST", "legs": []}, client=client, max_rounds=3)

    # Round 1's tool result was fed back as a tool_result user message.
    second_request = client.requests[1]
    roles = [m["role"] for m in second_request["messages"]]
    assert roles == ["user", "assistant", "user"]
    tool_results = second_request["messages"][2]["content"]
    assert tool_results[0]["type"] == "tool_result" and not tool_results[0]["is_error"]

    # Validation normalised and flagged paths.
    leg = out["legs"][0]
    assert leg["evidence"][0]["path"] == STUB
    assert "unknown_command" not in leg["evidence"][0]
    assert leg["evidence"][1]["unknown_command"] is True
    assert "unknown_command" not in leg["falsifiers"][0]
    assert leg["falsifiers"][1]["unknown_command"] is True


def test_deepdive_forces_dossier_on_final_round(monkeypatch, stub_command):
    from backend.thesis import deepdive, triage

    monkeypatch.setattr(triage, "availability",
                        lambda: {"enabled": True, "reason": None})
    dossier = {"proceed": False, "confidence": "low", "claim": "n/a",
               "summary": "could not verify", "legs": []}
    client = _ScriptedClient([
        _msg(_tool_use("run_command", {"path": STUB}, "t1")),
        _msg(_tool_use("deepdive_result", dossier, "t2")),
    ])
    out = deepdive.run({"symbol": "TEST", "legs": []}, client=client, max_rounds=1)
    assert out["proceed"] is False
    # The final round carried the forced tool_choice.
    assert client.requests[-1]["tool_choice"] == {"type": "tool", "name": "deepdive_result"}


@pytest.fixture()
def memory_db(tmp_path, monkeypatch):
    """Point the memory layer at a throwaway SQLite file."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.database import Base
    from backend.thesis import memory

    engine = create_engine("sqlite:///{}".format(tmp_path / "mem.db"))
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine)
    monkeypatch.setattr(memory, "SessionLocal", maker)
    return maker


def test_signal_events_upsert_idempotently(memory_db):
    from backend.models import SignalEvent, SignalRun
    from backend.thesis import memory

    rows = [{"symbol": "MGM", "known_on": "2025-12-09", "score": 2.76,
             "payload": {"family": "board_backed_strategic"}}]
    assert memory.record_events("insider_cluster", rows, kind="test") == 1
    # Same scan again: refreshed, not duplicated.
    rows[0]["score"] = 3.0
    assert memory.record_events("insider_cluster", rows, kind="test") == 0

    session = memory_db()
    events = session.query(SignalEvent).all()
    assert len(events) == 1
    assert events[0].score == 3.0
    assert events[0].fwd_1m is None  # outcomes start unknown
    runs = session.query(SignalRun).all()
    assert [r.events_new for r in runs] == [1, 0]
    session.close()


def test_grading_stamps_only_elapsed_horizons(memory_db, monkeypatch):
    import numpy as np
    import pandas as pd

    from backend.models import SignalEvent
    from backend.thesis import memory

    # An event 100 days old: 1m and 3m are gradeable, 6m/12m are not.
    known = (datetime.now(timezone.utc) - timedelta(days=100)).replace(tzinfo=None)
    memory.record_events("insider_cluster",
                         [{"symbol": "TSTA", "known_on": known.date().isoformat()}],
                         kind="test")

    # Fake panel: TSTA compounds +0.1%/session, SPY is flat.
    dates = pd.bdate_range(known - timedelta(days=5), periods=320)
    panel = pd.DataFrame({
        "TSTA": 100 * (1.001 ** np.arange(len(dates))),
        "SPY": np.full(len(dates), 100.0),
    }, index=dates)
    monkeypatch.setattr(memory, "_price_panel", lambda symbols, start: panel)

    out = memory.grade_pending()
    assert out["graded"] == 1

    session = memory_db()
    event = session.query(SignalEvent).one()
    assert event.fwd_1m == pytest.approx(1.001 ** 21 - 1, rel=1e-6)
    assert event.fwd_3m == pytest.approx(1.001 ** 63 - 1, rel=1e-6)
    assert event.fwd_6m is None and event.fwd_12m is None  # not elapsed yet
    session.close()

    report = memory.report()
    assert report[0]["family"] == "insider_cluster"
    assert report[0]["graded_1m"] == 1 and report[0]["graded_6m"] == 0
    assert report[0]["hit_rate_1m"] == 1.0


def test_memory_failure_never_breaks_the_scan(memory_db, monkeypatch):
    from backend.thesis import memory

    class _Boom:
        def __call__(self):
            raise RuntimeError("disk full")
    monkeypatch.setattr(memory, "SessionLocal", _Boom())
    # A dead memory layer returns None; it never raises into the scanner.
    assert memory.record_events("x", [{"symbol": "A", "known_on": "2026-01-01"}],
                                kind="test") is None
    memory.record_triage(None, "m", {}, [], {"candidates": []})  # must not raise
    memory.record_deepdive(None, "m", "A", {}, {"proceed": False}, None)


# --------------------------------------------------------------------------- #
# Learn: the step that turns a graded log into base rates
# --------------------------------------------------------------------------- #
def test_qualify_is_idempotent():
    from backend.thesis import memory

    assert memory.qualify("insider_cluster", "both") == "insider_cluster:both"
    assert memory.qualify("insider_cluster", None) == "insider_cluster"
    assert memory.qualify("insider_cluster", "insider_cluster") == "insider_cluster"
    # Requalifying an already-qualified family must not nest it.
    assert memory.qualify("insider_cluster", "insider_cluster:both") == "insider_cluster:both"


def test_report_splits_the_families_it_measures(memory_db):
    """A report that pools families is a single average that says nothing.

    An index fund crossing 10% and a board-backed strategic buyer are the
    distinction the funnel exists to draw; the base rates have to keep it.
    """
    from backend.thesis import memory

    memory.record_events("insider_cluster", [
        {"symbol": "AAA", "known_on": "2026-01-05", "family": "officer_conviction"},
        {"symbol": "BBB", "known_on": "2026-01-06", "family": "board_backed_strategic"},
        {"symbol": "CCC", "known_on": "2026-01-07", "family": "officer_conviction"},
    ], kind="test")

    assert {r["family"]: r["events"] for r in memory.report()} == {
        "insider_cluster:officer_conviction": 2,
        "insider_cluster:board_backed_strategic": 1,
    }


def test_backfill_requalifies_legacy_events_and_keeps_their_grades(memory_db):
    from backend.models import SignalEvent
    from backend.thesis import memory

    session = memory_db()
    session.add(SignalEvent(  # a row as the original scanner wrote it
        event_key=memory.event_key("insider_cluster", "MGM", "2025-12-09"),
        family="insider_cluster", symbol="MGM", known_on=datetime(2025, 12, 9),
        score=2.76, payload={"family": "board_backed_strategic"}, fwd_3m=0.12))
    session.commit()
    session.close()

    assert memory.backfill_families() == {"moved": 1, "merged": 0}

    session = memory_db()
    event = session.query(SignalEvent).one()
    assert event.family == "insider_cluster:board_backed_strategic"
    assert event.event_key == memory.event_key(
        "insider_cluster:board_backed_strategic", "MGM", "2025-12-09")
    assert event.fwd_3m == 0.12  # a stamped horizon cannot be recomputed; keep it
    session.close()

    assert memory.backfill_families() == {"moved": 0, "merged": 0}  # runs every boot


def test_backfill_merges_a_collision_rather_than_dropping_grades(memory_db):
    """The fixed scanner may already have written the row the backfill lands on."""
    from backend.models import SignalEvent
    from backend.thesis import memory

    session = memory_db()
    session.add(SignalEvent(  # legacy row, graded
        event_key=memory.event_key("insider_cluster", "MGM", "2025-12-09"),
        family="insider_cluster", symbol="MGM", known_on=datetime(2025, 12, 9),
        payload={"family": "both"}, fwd_1m=0.05, fwd_3m=0.12))
    session.add(SignalEvent(  # what the fixed scanner wrote afterwards, ungraded
        event_key=memory.event_key("insider_cluster:both", "MGM", "2025-12-09"),
        family="insider_cluster:both", symbol="MGM", known_on=datetime(2025, 12, 9),
        payload={"family": "both"}))
    session.commit()
    session.close()

    assert memory.backfill_families() == {"moved": 0, "merged": 1}

    session = memory_db()
    event = session.query(SignalEvent).one()  # the duplicate is gone
    assert event.family == "insider_cluster:both"
    assert (event.fwd_1m, event.fwd_3m) == (0.05, 0.12)  # grades carried across
    session.close()


def test_base_rate_is_withheld_until_it_means_something():
    from backend.thesis import memory

    thin = {"family": "insider_cluster:both", "graded_3m": 9,
            "hit_rate_3m": 1.0, "mean_excess_3m": 0.2}
    assert memory.describe_base_rate(thin) is None  # nine events is not a base rate
    assert memory.describe_base_rate(None) is None

    line = memory.describe_base_rate(
        {**thin, "graded_3m": 40, "hit_rate_3m": 0.42, "mean_excess_3m": -0.018})
    assert "40 events" in line
    assert "42% beat benchmark" in line
    assert "-1.8%" in line


def test_triage_card_carries_the_measured_base_rate():
    from backend.thesis import triage

    row = {"symbol": "MGM", "issuer": "MGM Resorts", "family": "both",
           "officer_buyers": 3, "officer_value": 5e6, "board_backed_value": 0,
           "last_filing": "2026-01-05", "buyers": "A; B", "total_buyers": 4,
           "has_ceo_cfo": True}
    assert "base rate" not in triage.build_card(row)  # unmeasured, so unclaimed
    assert "base rate (3m, measured): 40 events beat" in triage.build_card(
        row, base_rate="40 events beat")


# --------------------------------------------------------------------------- #
# The engine grades its own output too
# --------------------------------------------------------------------------- #
def test_evaluating_a_thesis_enters_it_in_the_signal_log(memory_db, stub_command):
    from backend.models import SignalEvent
    from backend.thesis import spine

    thesis = Thesis(id=7, title="t", claim="c", symbols="MGM, LVS",
                    source="deep_dive", status="open", direction="long", prior=0.6,
                    created_at=datetime(2026, 2, 2),
                    review_by=datetime.now(timezone.utc) + timedelta(days=30),
                    checks=[make_check(comparator="lt", threshold=5.0)])
    assert spine.evaluate_thesis(thesis) == "open"

    session = memory_db()
    events = session.query(SignalEvent).order_by(SignalEvent.symbol).all()
    assert [e.symbol for e in events] == ["LVS", "MGM"]  # a pair is two things to grade
    assert {e.family for e in events} == {"thesis:deep_dive"}
    assert events[0].known_on.date() == date(2026, 2, 2)  # anchored at creation
    assert events[0].payload["status"] == "open"
    session.close()

    # Re-evaluating refreshes the row rather than duplicating it.
    stub_command["rows"].append({"close": 4.0})
    assert spine.evaluate_thesis(thesis) == "broken"

    session = memory_db()
    assert session.query(SignalEvent).count() == 2
    assert session.query(SignalEvent).first().payload["status"] == "broken"
    session.close()


def test_a_thesis_with_no_symbols_is_not_logged(memory_db):
    from backend.models import SignalEvent
    from backend.thesis import spine

    spine.evaluate_thesis(Thesis(title="t", claim="c", symbols="", checks=[]))

    session = memory_db()
    assert session.query(SignalEvent).count() == 0  # nothing to price, nothing to learn
    session.close()


# --------------------------------------------------------------------------- #
# The clock that makes grading actually happen
# --------------------------------------------------------------------------- #
def test_grading_clock_can_be_switched_off(monkeypatch):
    from backend.thesis import scheduler

    monkeypatch.setattr(scheduler.settings, "grading_interval_hours", 0)
    assert scheduler.start() is None


def test_the_clock_keeps_sweeping_after_a_sweep_fails(monkeypatch):
    import asyncio
    import threading

    from backend.thesis import memory, scheduler

    calls, second_sweep = [], threading.Event()

    def _sweep(limit):
        calls.append(limit)
        if len(calls) == 1:
            raise RuntimeError("price API down")
        second_sweep.set()
        return {"graded": 3}

    monkeypatch.setattr(memory, "grade_pending", _sweep)
    monkeypatch.setattr(scheduler, "FIRST_SWEEP_DELAY_SECONDS", 0.0)

    async def drive():
        task = asyncio.create_task(scheduler._sweep_forever(0.01, 7))
        await asyncio.to_thread(second_sweep.wait, 5.0)
        await scheduler.stop(task)

    asyncio.run(drive())
    assert calls[:2] == [7, 7]  # a dead price API does not stop the clock
    assert second_sweep.is_set()


# --------------------------------------------------------------------------- #
# A falsifier is run before it is trusted
# --------------------------------------------------------------------------- #
def test_preflight_accepts_a_live_check_and_gives_it_a_first_reading(stub_command):
    value, state, problem = spine.preflight(make_check(comparator="lt", threshold=5.0))
    assert (value, state, problem) == (12.5, "holding", None)


def test_preflight_refuses_a_field_the_command_does_not_return(stub_command):
    """A check nobody can read looks tracked and watches nothing."""
    _, state, problem = spine.preflight(make_check(field="ebitda"))
    assert state == "error"
    assert "ebitda" in problem


def test_preflight_refuses_a_falsifier_that_is_already_true(stub_command):
    """close is 12.5, so "breaks below 20" is true the moment it is written."""
    _, state, problem = spine.preflight(make_check(comparator="lt", threshold=20.0))
    assert state == "broken"
    assert "already breached at creation" in problem


def _new_thesis(auth_client, **kw):
    body = {"title": "t", "claim": "c", "symbols": "AAA"}
    body.update(kw)
    return auth_client.post("/api/theses", json=body).json()


def test_an_unreadable_check_is_refused_at_the_door(auth_client, stub_command):
    thesis = _new_thesis(auth_client)
    response = auth_client.post(
        "/api/theses/{}/checks".format(thesis["id"]),
        json={"name": "n", "command_path": STUB, "field": "ebitda",
              "comparator": "lt", "threshold": 5.0},
    )
    assert response.status_code == 422
    assert "ebitda" in response.json()["detail"]
    # Nothing was stored: no falsifier is better than one that only errors.
    detail = auth_client.get("/api/theses/{}".format(thesis["id"])).json()
    assert detail["checks"] == []


def test_a_check_already_true_has_to_be_meant(auth_client, stub_command):
    thesis = _new_thesis(auth_client)
    url = "/api/theses/{}/checks".format(thesis["id"])
    body = {"name": "n", "command_path": STUB, "field": "close",
            "comparator": "lt", "threshold": 20.0}

    refused = auth_client.post(url, json=body)
    assert refused.status_code == 422
    assert "allow_breached=true" in refused.json()["detail"]

    # The caller who means it is not blocked, only made to say so.
    stored = auth_client.post(url + "?allow_breached=true", json=body)
    assert stored.status_code == 201
    assert stored.json()["status"] == "broken"


def test_a_healthy_check_is_stored_with_its_first_reading(auth_client, stub_command):
    thesis = _new_thesis(auth_client)
    stored = auth_client.post(
        "/api/theses/{}/checks".format(thesis["id"]),
        json={"name": "n", "command_path": STUB, "field": "close",
              "comparator": "lt", "threshold": 5.0},
    ).json()
    assert stored["status"] == "holding"
    assert stored["last_value"] == 12.5  # preflight leaves the reading behind
    assert stored["last_checked_at"] is not None


# --------------------------------------------------------------------------- #
# Review is a state, not a title prefix
# --------------------------------------------------------------------------- #
def test_a_hand_written_thesis_starts_reviewed_and_can_be_handed_back(auth_client):
    thesis = _new_thesis(auth_client, title="mine")
    assert thesis["reviewed_at"] is not None

    def queue():
        return [t["id"] for t in auth_client.get("/api/theses?reviewed=false").json()]

    assert thesis["id"] not in queue()
    auth_client.patch("/api/theses/{}".format(thesis["id"]), json={"reviewed": False})
    assert thesis["id"] in queue()
    auth_client.patch("/api/theses/{}".format(thesis["id"]), json={"reviewed": True})
    assert thesis["id"] not in queue()


def test_review_state_rides_along_into_the_signal_log(memory_db, stub_command):
    from backend.models import SignalEvent
    from backend.thesis import memory

    thesis = Thesis(title="t", claim="c", symbols="AAA", status="open",
                    source="deep_dive", created_at=datetime(2026, 1, 5))
    thesis.checks = []
    memory.record_thesis(thesis)

    session = memory_db()
    event = session.query(SignalEvent).one()
    # A draft nobody has looked at is logged and graded like anything else;
    # the flag is recorded so the report can ask about it later.
    assert event.payload["reviewed"] is False
    session.close()


# --------------------------------------------------------------------------- #
# What a company says about its own concentration
# --------------------------------------------------------------------------- #
def test_concentration_line_takes_the_largest_and_says_whose_books():
    from backend.thesis import triage

    rows = [
        {"relationship": "customer", "symbol": "SSNLF", "exposure_pct": 12.0,
         "pct_of": "CRUS net sales", "form": "10-K", "filing_date": "2024-05-03"},
        {"relationship": "customer", "symbol": "AAPL", "exposure_pct": 91.0,
         "pct_of": "CRUS net sales", "form": "10-K", "filing_date": "2024-05-03"},
    ]
    assert triage.describe_concentration(rows) == (
        "customer AAPL = 91% of CRUS net sales (10-K 2024-05-03)")


def test_a_filing_that_named_nobody_claims_nothing():
    """Silence is the norm for a large cap, never evidence of diversification."""
    from backend.thesis import triage

    assert triage.describe_concentration([]) is None
    assert triage.describe_concentration(None) is None
    assert triage.describe_concentration([{"symbol": "X", "exposure_pct": None}]) is None


def test_triage_card_carries_the_concentration_when_there_is_one():
    from backend.thesis.triage import build_card

    row = {"symbol": "CRUS", "issuer": "Cirrus Logic", "family": "officer_conviction"}
    assert "concentration" not in build_card(row)
    card = build_card(row, concentration="customer AAPL = 91% of CRUS net sales (10-K 2024-05-03)")
    assert "concentration (self-disclosed): customer AAPL = 91%" in card


# --------------------------------------------------------------------------- #
# Lift: does the expensive half beat the cheap half?
# --------------------------------------------------------------------------- #
def _graded(session, family, count, excess, tag, first_day=1):
    from backend.models import SignalEvent
    from backend.thesis import memory

    for i in range(count):
        anchor = "2026-01-{:02d}".format(first_day + i)
        symbol = "{}{}".format(tag, i)
        session.add(SignalEvent(
            event_key=memory.event_key(family, symbol, anchor),
            family=family, symbol=symbol,
            known_on=datetime.fromisoformat(anchor), fwd_3m=excess))


def test_lift_is_withheld_until_both_sides_have_history(memory_db):
    from backend.thesis import memory

    session = memory_db()
    _graded(session, "insider_cluster:officer_conviction", 12, 0.02, "IC")
    _graded(session, "thesis:deep_dive", 4, 0.09, "TH")
    session.commit()
    session.close()

    rows = {r["family"]: r for r in memory.report()}
    # Four theses is not a measurement, so no lift is claimed over them.
    assert "lift_3m" not in rows["thesis:deep_dive"]
    # And a scanner family never gets one: it *is* the baseline.
    assert "lift_3m" not in rows["insider_cluster:officer_conviction"]


def test_lift_measures_theses_against_the_scanners_they_came_from(memory_db):
    from backend.thesis import memory

    session = memory_db()
    _graded(session, "insider_cluster:officer_conviction", 10, 0.02, "IC")
    _graded(session, "insider_cluster:board_backed_strategic", 10, 0.04, "BB", first_day=11)
    _graded(session, "thesis:deep_dive", 10, 0.09, "TH")
    session.commit()
    session.close()

    row = {r["family"]: r for r in memory.report()}["thesis:deep_dive"]
    # The baseline pools every scanner family: (0.02 + 0.04) / 2 = 0.03.
    assert row["baseline_graded_3m"] == 20
    assert row["baseline_mean_excess_3m"] == pytest.approx(0.03)
    assert row["lift_3m"] == pytest.approx(0.06)


def test_preflight_refuses_a_deadline_that_has_already_passed(stub_command):
    """A check past its by_date is graded as held from the moment it is
    written, so it is a falsifier that can never fire."""
    past = datetime.now(timezone.utc) - timedelta(days=5)
    _, state, problem = spine.preflight(make_check(threshold=1.0, by_date=past))
    assert state == "expired"
    assert "can never fire" in problem


def test_a_check_with_a_dead_deadline_is_refused(auth_client, stub_command):
    thesis = _new_thesis(auth_client)
    response = auth_client.post(
        "/api/theses/{}/checks".format(thesis["id"]),
        json={"name": "n", "command_path": STUB, "field": "close",
              "comparator": "lt", "threshold": 1.0,
              "by_date": (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()},
    )
    assert response.status_code == 422
    assert "already passed" in response.json()["detail"]
    assert auth_client.get("/api/theses/{}".format(thesis["id"])).json()["checks"] == []
