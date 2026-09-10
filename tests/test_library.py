"""The Library: path discipline, the file round trip, past-test snapshots.

Every test points the store at a scratch directory, so nothing touches the
repo's real library/ or notebooks/. Nothing here re-runs a backtest — the
snapshot's degrade path and endpoint guards are the units under test.
"""
from __future__ import annotations

import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from backend import library
from backend.config import settings


@pytest.fixture()
def lib_base(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "library_base_dir", str(tmp_path))
    (tmp_path / "library").mkdir()
    (tmp_path / "notebooks").mkdir()
    return tmp_path


# --------------------------------------------------------------------------- #
# The router
# --------------------------------------------------------------------------- #
def test_listing_requires_auth(client):
    assert client.get("/api/library/files").status_code == 401


def test_save_list_read_delete_round_trip(auth_client, lib_base):
    entry = auth_client.post(
        "/api/library/save",
        json={"path": "library/notes/idea.md", "content": "# hello"}).json()
    assert entry["path"] == "library/notes/idea.md" and entry["kind"] == "md"
    files = auth_client.get("/api/library/files").json()["files"]
    assert any(f["path"] == "library/notes/idea.md" for f in files)
    read = auth_client.get(
        "/api/library/file", params={"path": "library/notes/idea.md"}).json()
    assert read["content"] == "# hello" and read["binary"] is False
    assert auth_client.post(
        "/api/library/delete", json={"path": "library/notes/idea.md"}
    ).json() == {"deleted": True}
    assert auth_client.post(
        "/api/library/delete", json={"path": "library/notes/idea.md"}
    ).json() == {"deleted": False}


@pytest.mark.parametrize("bad", [
    "../secrets.txt",
    "library/../backend/config.py",
    "/etc/passwd",
    "backend/main.py",          # a real repo path, but not a Library root
    "library/..sneaky/x.txt",
])
def test_paths_outside_the_roots_are_refused(auth_client, lib_base, bad):
    assert auth_client.post(
        "/api/library/save", json={"path": bad, "content": "x"}).status_code == 400
    assert auth_client.get(
        "/api/library/file", params={"path": bad}).status_code == 400


def test_extensionless_files_are_refused(auth_client, lib_base):
    r = auth_client.post(
        "/api/library/save", json={"path": "library/noext", "content": "x"})
    assert r.status_code == 400


def test_binary_files_report_instead_of_previewing(auth_client, lib_base):
    (lib_base / "library" / "blob.bin").write_bytes(b"\x00\x01\x02")
    d = auth_client.get(
        "/api/library/file", params={"path": "library/blob.bin"}).json()
    assert d["binary"] is True and d["content"] is None


def test_download_serves_raw_bytes(auth_client, lib_base):
    (lib_base / "library" / "blob.bin").write_bytes(b"\x00\x01")
    r = auth_client.get(
        "/api/library/download", params={"path": "library/blob.bin"})
    assert r.status_code == 200 and r.content == b"\x00\x01"


def test_hidden_and_checkpoint_files_stay_out_of_the_list(auth_client, lib_base):
    (lib_base / "notebooks" / ".ipynb_checkpoints").mkdir()
    (lib_base / "notebooks" / ".ipynb_checkpoints" / "x-checkpoint.ipynb").write_text("{}")
    (lib_base / "notebooks" / "real.ipynb").write_text("{}")
    files = [f["path"] for f in auth_client.get("/api/library/files").json()["files"]]
    assert "notebooks/real.ipynb" in files
    assert not any(".ipynb_checkpoints" in p for p in files)


# --------------------------------------------------------------------------- #
# Past-test snapshots
# --------------------------------------------------------------------------- #
def _fake_run() -> SimpleNamespace:
    return SimpleNamespace(
        id=7, strategy="sma_cross", symbols="AAPL,MSFT",
        start="2024-01-01", end="2024-06-30",
        params_json='{"fast": 10}', metrics_json='{"sharpe": 1.2}',
        sharpe=1.2, total_return=0.15, created_at=datetime(2024, 7, 1, 12, 0))


def test_snapshot_without_rerun_saves_the_stored_record(lib_base):
    out = library.snapshot_test(_fake_run(), rerun=False)
    assert out["warnings"] == []
    (saved,) = out["saved"]
    assert saved["path"] == "library/tests/2024-07-01-sma_cross-7.json"
    doc = json.loads((lib_base / saved["path"]).read_text())
    assert doc["symbols"] == ["AAPL", "MSFT"]
    assert doc["params"] == {"fast": 10} and doc["metrics"] == {"sharpe": 1.2}


def test_snapshot_endpoint_scopes_to_the_owner(auth_client, lib_base):
    # A run id nobody owns — and certainly not this fresh account.
    assert auth_client.post("/api/library/tests/999999").status_code == 404


def test_snapshot_endpoint_saves_an_owned_run(auth_client, lib_base, monkeypatch):
    me = auth_client.get("/api/auth/me").json()
    from backend.database import SessionLocal
    from backend.models import BacktestRun

    db = SessionLocal()
    run = BacktestRun(owner_id=me["id"], strategy="sma_cross", symbols="AAPL",
                      start="2024-01-01", end="2024-02-01",
                      params_json="{}", metrics_json='{"total_return": 0.1}',
                      sharpe=1.0, total_return=0.1)
    db.add(run)
    db.commit()
    rid = run.id
    db.close()
    # The re-run needs the network; the degrade path is proven above, so the
    # endpoint test stubs the writer and checks the wiring around it.
    monkeypatch.setattr(
        library, "snapshot_test",
        lambda run, rerun=True: {"saved": [{"path": "library/tests/x.json"}],
                                 "warnings": []})
    d = auth_client.post(f"/api/library/tests/{rid}").json()
    assert d["saved"][0]["path"] == "library/tests/x.json"
