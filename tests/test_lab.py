"""The embedded-tools endpoints: auth, status shape, guards, state mapping.

No test spawns a real JupyterLab or VS Code — the unit here is the manager's
state reporting and the router's guards, so probes and persisted records are
stubbed. (Start/stop against the real servers is exercised by hand; a CI box
has neither binary.)
"""
from __future__ import annotations

from backend.config import settings
from backend.lab import _Jupyter, manager


# --------------------------------------------------------------------------- #
# The router
# --------------------------------------------------------------------------- #
def test_status_requires_auth(client):
    assert client.get("/api/lab/status").status_code == 401


def test_status_reports_both_tools(auth_client):
    data = auth_client.get("/api/lab/status").json()
    assert data["enabled"] is True  # the test env keeps MFT_DEBUG's default
    assert set(data["tools"]) == {"jupyter", "vscode"}
    for st in data["tools"].values():
        assert {"installed", "state", "port", "path", "token"} <= set(st)
        assert st["state"] in ("ready", "starting", "stopped", "port_busy")


def test_start_refuses_when_switched_off(auth_client, monkeypatch):
    monkeypatch.setattr(settings, "lab_enabled", False)
    r = auth_client.post("/api/lab/jupyter/start")
    assert r.status_code == 403
    assert auth_client.post("/api/lab/jupyter/stop").status_code == 403


def test_unknown_tool_is_404(auth_client):
    assert auth_client.post("/api/lab/nope/start").status_code == 404


def test_start_refuses_a_busy_port_it_does_not_own(auth_client, monkeypatch):
    tool = manager.tools["jupyter"]
    monkeypatch.setattr(tool, "probe", lambda: "ready")
    monkeypatch.setattr(tool, "_load_state", lambda: None)
    r = auth_client.post("/api/lab/jupyter/start")
    assert r.status_code == 409
    assert "already serving" in r.json()["detail"]


def test_start_reports_a_missing_binary(auth_client, monkeypatch):
    tool = manager.tools["vscode"]
    monkeypatch.setattr(tool, "binary", lambda: None)
    monkeypatch.setattr(tool, "probe", lambda: None)
    monkeypatch.setattr(tool, "_load_state", lambda: None)
    r = auth_client.post("/api/lab/vscode/start")
    assert r.status_code == 409
    assert "not found" in r.json()["detail"]


def test_stop_without_a_server_is_a_no_op(auth_client, monkeypatch):
    tool = manager.tools["vscode"]
    monkeypatch.setattr(tool, "probe", lambda: None)
    monkeypatch.setattr(tool, "_load_state", lambda: None)
    assert auth_client.post("/api/lab/vscode/stop").json() == {"stopped": False}


# --------------------------------------------------------------------------- #
# State mapping (throwaway tool instances; nothing shared, nothing spawned)
# --------------------------------------------------------------------------- #
def test_adopted_server_reports_ready_with_its_token():
    tool = _Jupyter()
    tool.probe = lambda: "ready"
    tool._load_state = lambda: {
        "pid": 1, "port": tool.port, "token": "tok-abc", "started_at": 5.0}
    st = tool.status()
    assert st["state"] == "ready"
    assert st["token"] == "tok-abc"
    assert st["path"] == "/lab"


def test_a_foreign_server_reports_port_busy_without_a_token():
    tool = _Jupyter()
    tool.probe = lambda: "ready"
    tool._load_state = lambda: None
    st = tool.status()
    assert st["state"] == "port_busy"
    assert st["token"] is None


def test_nothing_listening_reports_stopped():
    tool = _Jupyter()
    tool.probe = lambda: None
    tool._load_state = lambda: None
    st = tool.status()
    assert st["state"] == "stopped"
    assert st["token"] is None and st["started_at"] is None


def test_a_record_for_another_port_is_ignored():
    """A stale record from a different port config must not be adopted."""
    tool = _Jupyter()
    tool._state_file.parent.mkdir(parents=True, exist_ok=True)
    tool._state_file.write_text('{"pid": 1, "port": 1, "token": "stale"}')
    try:
        assert tool._load_state() is None
    finally:
        tool._state_file.unlink()
