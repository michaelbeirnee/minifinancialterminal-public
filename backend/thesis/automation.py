"""Automatic execution of every registry-approved deterministic idea funnel.

The funnel registry, not this module, decides eligibility.  A source opts in
with ``automatic=True`` only when its declared defaults define a complete
research universe; a source such as shared-end-market read-through stays
manual because a hub symbol is part of the question rather than a tuning knob.

One sweep is deliberately sequential. Several funnels fan out internally and
SEC endpoints are rate-limited, so parallelising twenty top-level scans turns a
background convenience into a denial of service against the free providers.
Each funnel is isolated: an empty result is a successful observation, one dead
provider becomes one failed source, and the rest of the sweep continues.

The existing ``signal_runs`` table is the durable audit trail. Individual
scanners already write their successful runs there; this module adds a single
``automatic_idea_sweep`` row containing the per-source outcome, and writes the
otherwise-missing empty/error source attempts. No model calls are made here.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from time import monotonic
import threading
from typing import Any, Dict, Iterable, List, Optional, Sequence

from sqlalchemy.orm import Session

from ..config import settings
from ..core.errors import EmptyDataError
from ..core.registry import execute
from ..database import SessionLocal
from ..models import SignalRun
from . import sources

log = logging.getLogger(__name__)

SWEEP_KIND = "automatic_idea_sweep"
FIRST_SWEEP_DELAY_SECONDS = 120.0

# One in-process deployment is the supported topology for the stateful SQLite
# app. This guard prevents the scheduled task and a user's Run now request from
# starting the same expensive provider sweep at once.
_run_lock = threading.Lock()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _naive_utc(value: datetime) -> datetime:
    """SQLite returns naive UTC datetimes; Postgres may retain the timezone."""
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def eligible_sources() -> List[sources.Source]:
    """Resolved automatic sources, kept in registry order.

    Resolution happens before the sweep so a source whose command was forgotten
    is reported as an eligibility problem instead of failing halfway through a
    supposedly safe run.
    """
    eligible: List[sources.Source] = []
    for source in sources.SOURCES.values():
        if source.automatic:
            eligible.append(sources.resolve(source))
    return eligible


def _latest_sweep(
    session: Session, statuses: Optional[Sequence[str]] = None
) -> Optional[SignalRun]:
    query = session.query(SignalRun).filter(SignalRun.kind == SWEEP_KIND)
    if statuses:
        query = query.filter(SignalRun.status.in_(tuple(statuses)))
    return query.order_by(SignalRun.ran_at.desc(), SignalRun.id.desc()).first()


def _serialise_sweep(row: Optional[SignalRun]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    parameters = dict(row.parameters or {})
    return {
        "id": row.id,
        "status": row.status,
        "trigger": parameters.get("trigger"),
        "started_at": row.ran_at.isoformat() if row.ran_at else None,
        "finished_at": parameters.get("finished_at"),
        "duration_ms": row.duration_ms,
        "sources_total": parameters.get("sources_total", 0),
        "sources_succeeded": parameters.get("sources_succeeded", 0),
        "sources_empty": parameters.get("sources_empty", 0),
        "sources_failed": parameters.get("sources_failed", 0),
        "candidates": row.events_seen,
        "runs": parameters.get("runs", []),
        "error": row.error,
    }


def status() -> Dict[str, Any]:
    """Scheduler configuration, eligible menu and the latest durable sweep."""
    session = SessionLocal()
    try:
        latest = _latest_sweep(session)
    finally:
        session.close()

    interval = float(settings.idea_sweep_interval_hours)
    next_due = None
    if latest is not None and interval > 0 and latest.status != "running":
        next_due = (_naive_utc(latest.ran_at) + timedelta(hours=interval)).isoformat()
    menu: List[Dict[str, Any]] = []
    eligibility_errors: List[str] = []
    for source in sources.SOURCES.values():
        if not source.automatic:
            continue
        try:
            sources.resolve(source)
        except LookupError as exc:
            eligibility_errors.append(str(exc))
            continue
        menu.append({
            "name": source.name,
            "label": source.label,
            "command": source.command,
            "universe": source.universe,
            "parameters": source.resolve_params({}),
        })
    return {
        "enabled": interval > 0,
        "interval_hours": interval,
        "running": _run_lock.locked(),
        "next_due": next_due,
        "eligible_count": len(menu),
        "eligible_sources": menu,
        "eligibility_errors": eligibility_errors,
        "latest": _serialise_sweep(latest),
        "disclaimer": (
            "Automatic runs execute deterministic attention funnels only. "
            "They do not call model triage, promote candidates, or create theses."
        ),
    }


def _record_non_emitting_attempt(source: sources.Source, params: Dict[str, Any],
                                  run_status: str, duration_ms: int,
                                  error: Optional[str]) -> None:
    """Persist attempts whose scanner could not write its own successful run."""
    session = SessionLocal()
    try:
        session.add(SignalRun(
            kind=source.family_namespace,
            parameters={**params, "automatic": True},
            events_seen=0,
            events_new=0,
            duration_ms=duration_ms,
            status=run_status,
            error=error,
        ))
        session.commit()
    except Exception:  # noqa: BLE001 - audit failure must not stop the sweep
        session.rollback()
        log.exception("could not persist automatic source attempt for %s", source.name)
    finally:
        session.close()


def _select_sources(names: Optional[Iterable[str]]) -> List[sources.Source]:
    allowed = {source.name: source for source in eligible_sources()}
    if names is None:
        return list(allowed.values())
    if isinstance(names, str):
        names = names.split(",")
    requested = list(dict.fromkeys(
        str(name).strip().lower() for name in names if str(name).strip()
    ))
    unknown = [name for name in requested if name not in allowed]
    if unknown:
        raise ValueError(
            "not eligible for automatic execution: {}".format(", ".join(sorted(unknown)))
        )
    return [allowed[name] for name in requested]


def _not_due(interval_hours: float) -> Optional[Dict[str, Any]]:
    if interval_hours <= 0:
        return None
    session = SessionLocal()
    try:
        latest = _latest_sweep(session, statuses=("complete", "partial", "failed"))
    finally:
        session.close()
    if latest is None:
        return None
    due = _naive_utc(latest.ran_at) + timedelta(hours=interval_hours)
    if _utcnow().replace(tzinfo=None) >= due:
        return None
    return {
        "status": "skipped",
        "note": "automatic idea sweep is not due yet",
        "next_due": due.isoformat(),
        "latest": _serialise_sweep(latest),
    }


def run_sweep(trigger: str = "manual", source_names: Optional[Iterable[str]] = None,
              due_only: bool = False) -> Dict[str, Any]:
    """Run selected eligible funnels and persist one auditable sweep summary.

    ``due_only`` is used by the clock. Manual runs intentionally bypass it, so
    an operator can refresh after fixing a provider without changing the global
    cadence. Concurrent requests receive a clean ``already_running`` response.
    """
    trigger = str(trigger or "manual").strip().lower()[:24]
    if due_only:
        skipped = _not_due(float(settings.idea_sweep_interval_hours))
        if skipped is not None:
            return skipped
    if not _run_lock.acquire(blocking=False):
        return {"status": "already_running", "note": "an idea sweep is already in progress"}

    clock = monotonic()
    session: Optional[Session] = None
    sweep_id: Optional[int] = None
    try:
        selected = _select_sources(source_names)
        session = SessionLocal()
        sweep = SignalRun(
            kind=SWEEP_KIND,
            parameters={
                "trigger": trigger,
                "eligible": [source.name for source in selected],
                "sources_total": len(selected),
                "runs": [],
            },
            status="running",
        )
        session.add(sweep)
        session.commit()
        session.refresh(sweep)
        sweep_id = sweep.id
        session.close()
        session = None

        runs: List[Dict[str, Any]] = []
        total_candidates = 0
        succeeded = empty = failed = 0
        for source in selected:
            params = source.resolve_params({})
            source_clock = monotonic()
            outcome: Dict[str, Any] = {
                "source": source.name,
                "label": source.label,
                "universe": source.universe,
                "command": source.command,
                "parameters": params,
            }
            try:
                result = execute(source.command, **params)
                rows = result.results if isinstance(result.results, list) else [result.results]
                symbols = [str(row.get("symbol")) for row in rows
                           if isinstance(row, dict) and row.get("symbol")]
                outcome.update({
                    "status": "ok",
                    "candidates": len(rows),
                    "symbols": symbols[:40],
                    "provider": result.provider,
                    "as_of": result.extra.get("as_of"),
                    "warnings": list(result.warnings[:3]),
                })
                total_candidates += len(rows)
                succeeded += 1
            except EmptyDataError as exc:
                outcome.update({"status": "empty", "candidates": 0, "note": str(exc)[:300]})
                empty += 1
                _record_non_emitting_attempt(
                    source, params, "empty", round((monotonic() - source_clock) * 1000),
                    str(exc)[:1000],
                )
            except Exception as exc:  # noqa: BLE001 - one source never ends the sweep
                message = "{}: {}".format(type(exc).__name__, str(exc))[:1000]
                outcome.update({"status": "error", "candidates": 0, "error": message})
                failed += 1
                _record_non_emitting_attempt(
                    source, params, "error", round((monotonic() - source_clock) * 1000),
                    message,
                )
                log.warning("automatic idea source %s failed: %s", source.name, message)
            outcome["duration_ms"] = round((monotonic() - source_clock) * 1000)
            runs.append(outcome)

        final_status = "failed" if failed == len(selected) and selected else (
            "partial" if failed else "complete"
        )
        finished = _utcnow()
        duration_ms = round((monotonic() - clock) * 1000)
        session = SessionLocal()
        sweep = session.query(SignalRun).filter(SignalRun.id == sweep_id).one()
        sweep.parameters = {
            "trigger": trigger,
            "eligible": [source.name for source in selected],
            "sources_total": len(selected),
            "sources_succeeded": succeeded,
            "sources_empty": empty,
            "sources_failed": failed,
            "finished_at": finished.isoformat(),
            "runs": runs,
        }
        sweep.events_seen = total_candidates
        sweep.duration_ms = duration_ms
        sweep.status = final_status
        sweep.error = "{} source(s) failed".format(failed) if failed else None
        session.commit()
        session.refresh(sweep)
        return _serialise_sweep(sweep) or {}
    except Exception as exc:
        if session is not None:
            session.rollback()
        if sweep_id is not None:
            failed_session = SessionLocal()
            try:
                sweep = failed_session.query(SignalRun).filter(SignalRun.id == sweep_id).one()
                sweep.status = "failed"
                sweep.duration_ms = round((monotonic() - clock) * 1000)
                sweep.error = "{}: {}".format(type(exc).__name__, str(exc))[:1000]
                failed_session.commit()
            finally:
                failed_session.close()
        raise
    finally:
        if session is not None:
            session.close()
        _run_lock.release()


async def _sweep_forever(interval_seconds: float) -> None:
    delay = FIRST_SWEEP_DELAY_SECONDS
    while True:
        await asyncio.sleep(delay)
        delay = interval_seconds
        try:
            result = await asyncio.to_thread(run_sweep, "scheduled", None, True)
            if result.get("status") not in ("skipped", "already_running"):
                log.info("Automatic idea sweep finished: %s", result)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the clock outlives a broken sweep
            log.exception("automatic idea sweep failed before completion")


def start() -> Optional[asyncio.Task]:
    """Launch the automatic idea clock, or return ``None`` when disabled."""
    hours = float(settings.idea_sweep_interval_hours)
    if hours <= 0:
        log.info("Automatic idea sweeps are disabled")
        return None
    log.info("Automatic idea sweep every %.1fh", hours)
    return asyncio.create_task(
        _sweep_forever(hours * 3600.0), name="automatic-idea-sweep"
    )


async def stop(task: Optional[asyncio.Task]) -> None:
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
