"""Automatic 13F capture for the watched funds.

A 13F-HR is filed once a quarter, up to 45 days after quarter end, and the
filings cluster into a few deadline days. This clock checks every watched
fund's EDGAR submissions index on an interval and records any newly filed
book into the append-only ``raw_observations`` store (source ``13f_book``,
via :func:`holders.record_13f`) the first time it is seen — so the Hedge
Fund Viewer's Historical tab, the history command and the diff command all
serve fresh filings from local record without anyone pressing a button.

The check itself is cheap: one submissions-index read per fund, and the
heavy information-table download happens only for a filing not yet on
record — after the first full pass, a daily sweep downloads nothing at all
outside the quarterly filing windows. One sweep runs at a time; the manual
command and the clock share the same lock.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from ..config import settings
from . import holders

log = logging.getLogger("mft.thesis.fund_watch")

#: Grace before the first scheduled pass, so boot is never blocked on EDGAR.
FIRST_SWEEP_DELAY_SECONDS = 120.0

_run_lock = threading.Lock()

#: Summary of the newest completed pass, whatever triggered it. In-memory on
#: purpose: the recorded books themselves are the durable output.
_last: Optional[Dict[str, Any]] = None


def last_sweep() -> Optional[Dict[str, Any]]:
    return dict(_last) if _last else None


def sweep_watched(trigger: str = "manual") -> Dict[str, Any]:
    """One pass over the watchlist: record any 13F not yet on record.

    Returns ``{"status", "ran_at", "trigger", "checked", "recorded",
    "errors", "rows"}`` where each row reports one fund's outcome —
    ``recorded`` (a new filing was captured just now), ``current`` (the
    newest filing was already on record), or a note for a fund that could
    not be checked. Never raises for a single fund's failure.
    """
    global _last
    if not _run_lock.acquire(blocking=False):
        return {"status": "already_running",
                "note": "a fund sweep is already in progress"}
    try:
        rows: List[Dict[str, Any]] = []
        recorded = errors = 0
        for slug, meta in holders.WATCHLIST.items():
            row: Dict[str, Any] = {"slug": slug, "fund": meta["label"],
                                   "kind": meta["kind"]}
            try:
                resolved = holders.resolve_filer(meta["query"])
                if resolved is None:
                    row.update(status="unresolved",
                               note="no 13F filer found under this name")
                    rows.append(row)
                    continue
                newest = holders.filings_13f(resolved["cik"])[0]
                row.update(filer=resolved["name"], period=newest["period"],
                           filed=newest["filed"])
                if holders.recorded_13f(resolved["cik"], newest["period"]):
                    row["status"] = "current"
                else:
                    book = {"cik": str(resolved["cik"]), "filed": newest["filed"],
                            "period": newest["period"],
                            "accession": newest["accession"],
                            "positions": holders.thirteenf_positions(
                                resolved["cik"], newest["accession"])}
                    if holders.record_13f(book, resolved["name"]):
                        row["status"] = "recorded"
                        row["positions"] = len(book["positions"])
                        recorded += 1
                    else:
                        row.update(status="empty",
                                   note="the filing carried no information table")
            except Exception as exc:  # noqa: BLE001 - one fund never ends the pass
                row.update(status="error", note=str(exc)[:200])
                errors += 1
            rows.append(row)
        _last = {
            "status": "completed",
            "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "trigger": trigger,
            "checked": len(rows),
            "recorded": recorded,
            "errors": errors,
            "rows": rows,
        }
        return dict(_last)
    finally:
        _run_lock.release()


async def _sweep_forever(interval_seconds: float) -> None:
    delay = FIRST_SWEEP_DELAY_SECONDS
    while True:
        await asyncio.sleep(delay)
        delay = interval_seconds
        try:
            result = await asyncio.to_thread(sweep_watched, "scheduled")
            if result.get("status") == "completed":
                log.info("Fund 13F sweep: %s checked, %s newly recorded, %s errors",
                         result["checked"], result["recorded"], result["errors"])
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the clock outlives a broken sweep
            log.exception("fund 13F sweep failed before completion")


def start() -> Optional[asyncio.Task]:
    """Launch the fund-capture clock, or return ``None`` when disabled."""
    hours = float(settings.fund_sweep_interval_hours)
    if hours <= 0:
        log.info("Automatic fund 13F sweeps are disabled")
        return None
    log.info("Automatic fund 13F sweep every %.1fh", hours)
    return asyncio.create_task(
        _sweep_forever(hours * 3600.0), name="fund-13f-sweep"
    )


async def stop(task: Optional[asyncio.Task]) -> None:
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
