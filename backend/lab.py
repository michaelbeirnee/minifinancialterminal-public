"""Embedded developer tools: a local JupyterLab and a local VS Code (serve-web).

The Notebook and VS Code tabs embed real servers in an iframe; this module only
owns their lifecycle — find the binary, start it on a fixed local port, report
its state, stop it. The browser then talks to each tool directly, so the tools'
own auth applies: Jupyter gets a random token minted here per start, VS Code
runs token-less but bound to 127.0.0.1 (the whole surface follows the
playground's rule of being off when MFT_DEBUG=false unless switched on).

Deliberate lifecycle choice: these servers are NOT killed when the API stops.
A notebook's kernel state and an editor's unsaved buffers belong to the user,
and the API restarts far more often than either should die. Instead each start
persists ``{pid, port, token}`` under the cache dir and a restarted API adopts
a still-running server from that record; Stop verifies the recorded pid still
looks like the right program before signalling its process group (the ``code``
wrapper execs a ``code-tunnel`` child, so a plain terminate leaks the server).
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from .config import settings

REPO_ROOT = Path(__file__).resolve().parent.parent

#: The SPA may be served as localhost or 127.0.0.1 on any port; Jupyter's
#: default CSP (frame-ancestors 'self') would refuse the iframe without this.
FRAME_CSP = "frame-ancestors 'self' http://localhost:* http://127.0.0.1:*"

#: Where the app-bundle CLI lives when ``code`` is not on PATH.
_VSCODE_FALLBACKS = (
    "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code",
    str(Path.home() / "Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"),
)
_JUPYTER_FALLBACKS = ("/opt/homebrew/bin/jupyter", "/usr/local/bin/jupyter")


class LabError(RuntimeError):
    """A start/stop request that cannot be honoured, with a user-facing reason."""


def _state_dir() -> Path:
    d = Path(settings.cache_dir) / "lab"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _http_status(url: str, timeout: float = 2.0) -> Optional[int]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status
    except Exception:  # noqa: BLE001 - any failure just means "not reachable"
        return None


def _pid_command(pid: int) -> str:
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                             capture_output=True, text=True, timeout=5)
        return out.stdout.strip()
    except Exception:  # noqa: BLE001 - treat an unreadable table as "gone"
        return ""


class _Tool:
    """One embedded server: binary discovery, spawn, probe, adopt, stop."""

    name: str = ""
    #: Substring the recorded pid's command line must contain before Stop
    #: signals it — the guard against killing a stranger after pid reuse.
    command_marker: str = ""
    #: Path the iframe should load, relative to the tool's origin.
    frame_path: str = "/"

    def __init__(self) -> None:
        self.proc: Optional[subprocess.Popen] = None
        self.token: Optional[str] = None
        self.started_at: Optional[float] = None

    # ---- to be provided per tool ---------------------------------------- #
    @property
    def port(self) -> int:
        raise NotImplementedError

    def binary(self) -> Optional[str]:
        raise NotImplementedError

    def command(self, binary: str) -> list:
        raise NotImplementedError

    def probe(self) -> Optional[str]:
        """``"ready"``/``"starting"`` when something answers the port, else None."""
        raise NotImplementedError

    def prepare(self) -> None:
        """Optional pre-spawn setup (kernelspecs and the like)."""

    # ---- persisted adoption record --------------------------------------- #
    @property
    def _state_file(self) -> Path:
        return _state_dir() / f"{self.name}.json"

    def _save_state(self, pid: int) -> None:
        self._state_file.write_text(json.dumps(
            {"pid": pid, "port": self.port, "token": self.token,
             "started_at": self.started_at}))

    def _load_state(self) -> Optional[Dict[str, Any]]:
        try:
            rec = json.loads(self._state_file.read_text())
        except Exception:  # noqa: BLE001 - missing or corrupt means no record
            return None
        # A record for some other port configures nothing on this one.
        return rec if rec.get("port") == self.port else None

    def _adopt(self) -> bool:
        """Pick up a server a previous API process started, if it still answers."""
        rec = self._load_state()
        if rec is None or self.probe() is None:
            return False
        self.token = rec.get("token")
        self.started_at = rec.get("started_at")
        return True

    # ---- lifecycle -------------------------------------------------------- #
    def _alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> None:
        if self._alive() or self._adopt():
            return
        binary = self.binary()
        if binary is None:
            raise LabError(self.missing_hint())
        if self.probe() is not None:
            raise LabError(
                f"Port {self.port} is already serving something this API did not "
                f"start. Stop it, or point MFT_LAB_{self.name.upper()}_PORT elsewhere.")
        self.token = secrets.token_urlsafe(24)
        self.started_at = time.time()
        self.prepare()
        log = open(_state_dir() / f"{self.name}.log", "ab")
        try:
            # Its own session/process group: Stop can signal the whole tree, and
            # the server no longer dies with the API process.
            self.proc = subprocess.Popen(
                self.command(binary), cwd=str(REPO_ROOT),
                stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True, env={**os.environ, **self.extra_env()},
            )
        finally:
            log.close()
        self._save_state(self.proc.pid)

    def stop(self) -> bool:
        """Signal the server's process group. True if something was stopped."""
        pid: Optional[int] = self.proc.pid if self._alive() else None
        if pid is None:
            rec = self._load_state()
            if rec and self.command_marker in _pid_command(int(rec["pid"])):
                pid = int(rec["pid"])
        if pid is None:
            return False
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pid, sig)
            except ProcessLookupError:
                break
            except PermissionError:  # not ours after all — leave it alone
                return False
            for _ in range(20):
                if self.probe() is None:
                    break
                time.sleep(0.25)
            if self.probe() is None:
                break
        self.proc = None
        self.token = None
        self.started_at = None
        self._state_file.unlink(missing_ok=True)
        return True

    def missing_hint(self) -> str:
        raise NotImplementedError

    def extra_env(self) -> Dict[str, str]:
        return {}

    # ---- reporting -------------------------------------------------------- #
    def status(self) -> Dict[str, Any]:
        probe = self.probe()
        ours = self._alive() or self._adopt()
        if probe == "ready" and ours:
            state = "ready"
        elif probe is not None and not ours:
            state = "port_busy"
        elif probe == "starting" or (ours and probe is None):
            state = "starting"
        else:
            state = "stopped"
        return {
            "installed": self.binary() is not None,
            "state": state,
            "port": self.port,
            "path": self.frame_path,
            "token": self.token if state == "ready" else None,
            "started_at": self.started_at if state in ("ready", "starting") else None,
        }


class _Jupyter(_Tool):
    name = "jupyter"
    command_marker = "jupyter"
    frame_path = "/lab"

    @property
    def port(self) -> int:
        return settings.lab_jupyter_port

    def binary(self) -> Optional[str]:
        return shutil.which("jupyter") or next(
            (p for p in _JUPYTER_FALLBACKS if Path(p).exists()), None)

    def missing_hint(self) -> str:
        return ("JupyterLab is not installed. Install it with `brew install jupyterlab` "
                "or `pipx install jupyterlab`, then start it again from this tab.")

    def command(self, binary: str) -> list:
        return [
            binary, "lab", "--no-browser", "--ip", "127.0.0.1",
            "--port", str(self.port),
            # Fail loudly rather than drift to a port the iframe is not watching.
            "--ServerApp.port_retries=0",
            f"--IdentityProvider.token={self.token}",
            "--ServerApp.tornado_settings={'headers': {'Content-Security-Policy': \"%s\"}}" % FRAME_CSP,
            f"--ServerApp.root_dir={REPO_ROOT}",
        ]

    def extra_env(self) -> Dict[str, str]:
        # Keep workspaces/settings (and the venv kernelspec below) project-local.
        return {"JUPYTER_DATA_DIR": str(_state_dir() / "jupyter-data")}

    def prepare(self) -> None:
        """Offer the project venv as a kernel, so notebooks can import backend.*.

        Best-effort: no venv or no ipykernel just means the tab runs on the
        interpreter Jupyter itself was installed with.
        """
        venv_py = REPO_ROOT / ".venv" / "bin" / "python"
        if not venv_py.exists():
            return
        try:
            ok = subprocess.run([str(venv_py), "-c", "import ipykernel"],
                                capture_output=True, timeout=20).returncode == 0
        except Exception:  # noqa: BLE001 - a broken venv is a skipped kernel
            return
        if not ok:
            return
        spec = _state_dir() / "jupyter-data" / "kernels" / "mft-venv" / "kernel.json"
        spec.parent.mkdir(parents=True, exist_ok=True)
        spec.write_text(json.dumps({
            "argv": [str(venv_py), "-m", "ipykernel_launcher", "-f", "{connection_file}"],
            "display_name": "Python (MFT .venv)",
            "language": "python",
            # Notebooks live under notebooks/, so the repo root must be on the
            # path for `import backend` / `from backend.core.interface import mft`.
            "env": {"PYTHONPATH": str(REPO_ROOT)},
        }, indent=1))

    def probe(self) -> Optional[str]:
        # /api answers 200 with a version, token or not, on any Jupyter server.
        return "ready" if _http_status(f"http://127.0.0.1:{self.port}/api") == 200 else None


class _VSCode(_Tool):
    name = "vscode"
    command_marker = "code"
    frame_path = "/"

    @property
    def port(self) -> int:
        return settings.lab_vscode_port

    def binary(self) -> Optional[str]:
        return shutil.which("code") or next(
            (p for p in _VSCODE_FALLBACKS if Path(p).exists()), None)

    def missing_hint(self) -> str:
        return ("The VS Code CLI was not found. Install Visual Studio Code (its app "
                "bundle ships the `code` CLI this tab uses), then start it again.")

    def command(self, binary: str) -> list:
        return [
            binary, "serve-web", "--host", "127.0.0.1", "--port", str(self.port),
            # Local-only by the --host above; a connection token would land in
            # the iframe URL anyway, so it buys nothing here.
            "--without-connection-token",
            "--accept-server-license-terms", "--disable-telemetry",
            "--default-folder", str(REPO_ROOT),
        ]

    def probe(self) -> Optional[str]:
        # First-ever start answers 202 while the CLI downloads the web server.
        code = _http_status(f"http://127.0.0.1:{self.port}/")
        if code == 200:
            return "ready"
        if code is not None:
            return "starting"
        return None


class LabManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.tools: Dict[str, _Tool] = {"jupyter": _Jupyter(), "vscode": _VSCode()}

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {name: tool.status() for name, tool in self.tools.items()}

    def start(self, name: str) -> Dict[str, Any]:
        with self._lock:
            tool = self.tools[name]
            tool.start()
            return tool.status()

    def stop(self, name: str) -> bool:
        with self._lock:
            return self.tools[name].stop()


manager = LabManager()
