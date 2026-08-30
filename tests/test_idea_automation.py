"""Automatic idea funnels: eligibility, isolation, persistence and API shape."""
from __future__ import annotations

from backend.core.models import MFTObject
from backend.models import SignalRun
from backend.thesis import automation, sources


def _source(name: str) -> sources.Source:
    return sources.Source(
        name=name,
        label=name.title(),
        scope="Synthetic automatic source.",
        command="/test/{}".format(name),
        artifact_rule="Synthetic results can be wrong.",
        detail=lambda row: [],
        params={"limit": sources.Param("int", 5, 1, 10, "Rows.")},
        automatic=True,
    )


def test_only_sources_with_complete_default_universes_opt_in():
    eligible = automation.eligible_sources()

    assert eligible
    assert all(source.automatic for source in eligible)
    assert sources.get("read_through").automatic is False
    assert "read_through" not in {source.name for source in eligible}
    # Market-wide, sector and factor work all participate in one clock.
    assert sources.SECTOR_ROTATION in {source.name for source in eligible}
    assert sources.FACTOR_INVESTING in {source.name for source in eligible}
    assert "flagged_market" in {source.name for source in eligible}


def test_sweep_keeps_running_after_empty_and_failed_sources(monkeypatch):
    selected = [_source("works"), _source("empty"), _source("fails")]
    monkeypatch.setattr(automation, "eligible_sources", lambda: selected)

    def execute(path, **params):
        assert params == {"limit": 5}
        if path.endswith("/empty"):
            from backend.core.errors import EmptyDataError

            raise EmptyDataError("nothing cleared the gate")
        if path.endswith("/fails"):
            raise RuntimeError("provider unavailable")
        return MFTObject(
            results=[{"symbol": "AAA"}], provider="stub",
            warnings=["attention only"], extra={"as_of": "2026-08-20"},
            command=path,
        )

    monkeypatch.setattr(automation, "execute", execute)
    result = automation.run_sweep("test")

    assert result["status"] == "partial"
    assert result["sources_total"] == 3
    assert result["sources_succeeded"] == 1
    assert result["sources_empty"] == 1
    assert result["sources_failed"] == 1
    assert result["candidates"] == 1
    assert [run["status"] for run in result["runs"]] == ["ok", "empty", "error"]
    assert result["runs"][0]["symbols"] == ["AAA"]

    session = automation.SessionLocal()
    try:
        sweep = session.query(SignalRun).filter(SignalRun.id == result["id"]).one()
        assert sweep.kind == automation.SWEEP_KIND
        assert sweep.status == "partial"
        attempts = session.query(SignalRun).filter(
            SignalRun.kind.in_(("empty", "fails"))
        ).all()
        assert {attempt.status for attempt in attempts} == {"empty", "error"}
        assert all(attempt.parameters["automatic"] is True for attempt in attempts)
    finally:
        session.close()


def test_scheduled_sweep_does_not_repeat_inside_the_interval(monkeypatch):
    session = automation.SessionLocal()
    try:
        session.query(SignalRun).filter(SignalRun.kind == automation.SWEEP_KIND).delete()
        session.commit()
    finally:
        session.close()

    source = _source("due_once")
    monkeypatch.setattr(automation, "eligible_sources", lambda: [source])
    monkeypatch.setattr(
        automation, "execute",
        lambda path, **params: MFTObject(results=[{"symbol": "AAA"}], command=path),
    )
    monkeypatch.setattr(automation.settings, "idea_sweep_interval_hours", 24.0)

    first = automation.run_sweep("scheduled", due_only=True)
    second = automation.run_sweep("scheduled", due_only=True)

    assert first["status"] == "complete"
    assert second["status"] == "skipped"
    assert second["next_due"]


def test_concurrent_sweep_is_refused_cleanly():
    automation._run_lock.acquire()
    try:
        assert automation.run_sweep()["status"] == "already_running"
    finally:
        automation._run_lock.release()


def test_automatic_clock_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(automation.settings, "idea_sweep_interval_hours", 0)
    assert automation.start() is None


def test_automation_status_endpoint_is_read_only_and_lists_eligibility(auth_client):
    response = auth_client.get("/api/theses/automation/status")

    assert response.status_code == 200
    body = response.json()
    assert body["enabled"] is False  # disabled for the test environment
    assert body["eligible_count"] == len(automation.eligible_sources())
    assert all(source["name"] != "read_through" for source in body["eligible_sources"])
    assert "do not call model triage" in body["disclaimer"]


def test_manual_endpoint_rejects_a_context_bound_source(auth_client):
    response = auth_client.post("/api/theses/automation/run?sources=read_through")

    assert response.status_code == 422
    assert "not eligible" in response.json()["detail"]
