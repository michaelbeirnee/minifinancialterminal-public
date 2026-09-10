"""Political-money providers: USAspending contract flow and Senate lobbying filings.

Fiscal policy as machine-readable rows, both keyless:

* USAspending.gov — every federal contract award (recipient, agency, amount,
  date) plus quarterly obligation totals per recipient. Award flow leads a
  contractor's reported backlog and revenue by quarters.
* The Senate LDA filing API (lda.gov, anonymous access) — quarterly lobbying
  filings by client: who a company pays to work Washington, and how much.
"""
from __future__ import annotations

from typing import Optional, Tuple

import pandas as pd

from ..core.caching import TTL_DAILY, TTL_INTRADAY
from ..core.errors import EmptyDataError
from ..core.http import get_json

USASPENDING = "https://api.usaspending.gov/api/v2"
LDA = "https://lda.gov/api/v1/filings/"

# Contract award types (definitive contracts and delivery/purchase/BPA orders);
# grants and loans are a different trade.
_CONTRACTS = ["A", "B", "C", "D"]


def _filters(recipient: str, start: str, end: str) -> dict:
    return {
        "recipient_search_text": [recipient.strip()],
        "time_period": [{"start_date": start, "end_date": end}],
        "award_type_codes": _CONTRACTS,
    }


def usaspending_awards(recipient: str, months: int = 6, limit: int = 15) -> pd.DataFrame:
    """The newest contract awards naming ``recipient``, largest fields kept.

    ``Award Amount`` is the award's cumulative obligated value, not the size
    of the newest action — a decades-old IDV shows its lifetime total.
    """
    end = pd.Timestamp("today")
    start = end - pd.DateOffset(months=months)
    data = get_json(
        "{}/search/spending_by_award/".format(USASPENDING),
        method="POST",
        json_body={
            "filters": _filters(recipient, str(start.date()), str(end.date())),
            "fields": ["Award ID", "Recipient Name", "Start Date", "Award Amount",
                       "Awarding Agency", "Awarding Sub Agency", "Description"],
            "sort": "Start Date", "order": "desc", "limit": limit, "page": 1,
        },
        ttl=TTL_INTRADAY,
    )
    rows = [
        {
            "start_date": r.get("Start Date"),
            "recipient": r.get("Recipient Name"),
            "amount": r.get("Award Amount"),
            "agency": r.get("Awarding Agency"),
            "sub_agency": r.get("Awarding Sub Agency"),
            "description": (r.get("Description") or "")[:140] or None,
            "award_id": r.get("Award ID"),
        }
        for r in data.get("results") or []
    ]
    if not rows:
        raise EmptyDataError("No contract awards matching {!r} in the last {} months".format(
            recipient, months))
    return pd.DataFrame(rows)


def usaspending_trend(recipient: str, years: int = 3) -> pd.DataFrame:
    """Quarterly contract obligations to ``recipient`` — the award-flow series."""
    end = pd.Timestamp("today")
    start = end - pd.DateOffset(years=years)
    data = get_json(
        "{}/search/spending_over_time/".format(USASPENDING),
        method="POST",
        json_body={"group": "quarter",
                   "filters": _filters(recipient, str(start.date()), str(end.date()))},
        ttl=TTL_INTRADAY,
    )
    rows = []
    for r in data.get("results") or []:
        tp = r.get("time_period") or {}
        if tp.get("fiscal_year") and tp.get("quarter"):
            rows.append({
                "period": "FY{}Q{}".format(str(tp["fiscal_year"])[-2:], tp["quarter"]),
                "fiscal_year": int(tp["fiscal_year"]),
                "quarter": int(tp["quarter"]),
                "obligations": r.get("aggregated_amount"),
            })
    if not rows:
        raise EmptyDataError("No obligation history matching {!r}".format(recipient))
    return pd.DataFrame(rows).sort_values(["fiscal_year", "quarter"]).reset_index(drop=True)


def lobbying_filings(client: str, year: Optional[int] = None) -> Tuple[pd.DataFrame, dict]:
    """One year of Senate LDA filings for a client.

    Outside firms report ``income`` (what the client paid them); a company's
    own in-house registration reports ``expenses`` instead — ``amount`` merges
    the two. Amended filings can repeat a period, so the total is indicative.
    """
    year = year or pd.Timestamp("today").year
    data = get_json(LDA, params={
        "client_name": client.strip(), "filing_year": year, "page_size": 25,
    }, ttl=TTL_DAILY)
    rows = []
    for f in data.get("results") or []:
        income = f.get("income")
        expenses = f.get("expenses")
        amount = float(income) if income else (float(expenses) if expenses else None)
        rows.append({
            "period": f.get("filing_period_display"),
            "type": f.get("filing_type_display"),
            "client": (f.get("client") or {}).get("name"),
            "registrant": (f.get("registrant") or {}).get("name"),
            "amount": amount,
            "posted": str(f.get("dt_posted") or "")[:10] or None,
        })
    if not rows:
        raise EmptyDataError("No {} lobbying filings for {!r}".format(year, client))
    df = pd.DataFrame(rows)
    meta = {
        "year": year,
        "filings": int(data.get("count") or len(df)),
        "reported_total": int(df["amount"].fillna(0).sum()),
    }
    return df, meta
