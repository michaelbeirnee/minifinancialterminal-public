"""The Library: a file store for research artifacts, shared with the lab tools.

Files live in plain directories inside the repo — ``library/`` for anything
saved from the UI (past-test snapshots, scripts, notes) and ``notebooks/`` for
the Notebook tab's files. That location is the point: the embedded JupyterLab
and VS Code are rooted at the repo, so everything the Library lists is already
in their file trees, and a notebook on the *Python (MFT .venv)* kernel can
``pd.read_json`` a saved test or ``import backend`` against the same data
layer that produced it. Saving here IS saving there — no export step exists.

Paths in the API are always repo-relative POSIX strings whose first segment
names one of the two roots; anything else (absolute, ``..``, other repo dirs)
is refused before touching the filesystem. Files are shared between accounts,
exactly like the repo itself.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional

from .config import settings

#: The only directories the Library may list, read, write or delete in.
ROOTS = ("library", "notebooks")
#: Ceiling for one file's content through this API, read or written.
MAX_FILE_BYTES = 5_000_000
#: Listing cap — the Library is a shelf, not a filesystem browser.
MAX_LIST = 500


class LibraryError(ValueError):
    """A refused path or payload, with a user-facing reason."""


def _base() -> Path:
    return Path(settings.library_base_dir)


def resolve(rel: str) -> Path:
    """Map an API path to a real file, refusing anything outside the roots."""
    p = PurePosixPath(str(rel))
    if p.is_absolute() or not p.parts or p.parts[0] not in ROOTS:
        raise LibraryError(
            "Paths must be relative and start with one of: " + ", ".join(ROOTS))
    if any(part.startswith("..") for part in p.parts):
        raise LibraryError("Path segments may not start with '..'")
    full = (_base() / Path(*p.parts)).resolve()
    root = (_base() / p.parts[0]).resolve()
    if full != root and root not in full.parents:
        raise LibraryError("Path escapes the Library roots")
    return full


def _entry(full: Path, rel: str) -> Dict[str, Any]:
    st = full.stat()
    return {
        "path": rel,
        "size": st.st_size,
        "modified": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
        "kind": full.suffix.lstrip(".").lower() or "file",
    }


def _hidden(rel_parts: tuple) -> bool:
    return any(part.startswith(".") or part == "__pycache__" for part in rel_parts)


def list_files() -> List[Dict[str, Any]]:
    """Every visible file under the roots, newest first, capped at MAX_LIST."""
    out: List[Dict[str, Any]] = []
    for root_name in ROOTS:
        root = _base() / root_name
        if not root.is_dir():
            continue
        for full in root.rglob("*"):
            if not full.is_file():
                continue
            rel_parts = (root_name,) + full.relative_to(root).parts
            if _hidden(rel_parts):
                continue
            out.append(_entry(full, "/".join(rel_parts)))
    out.sort(key=lambda e: e["modified"], reverse=True)
    return out[:MAX_LIST]


def read_file(rel: str) -> Dict[str, Any]:
    """A file's content for preview. Binary files report themselves instead."""
    full = resolve(rel)
    if not full.is_file():
        raise LibraryError(f"No such file: {rel}")
    entry = _entry(full, rel)
    if entry["size"] > MAX_FILE_BYTES:
        return {**entry, "binary": False, "content": None,
                "note": "Too large to preview — download it instead."}
    raw = full.read_bytes()
    if b"\x00" in raw[:8192]:
        return {**entry, "binary": True, "content": None,
                "note": "Binary file — download it instead."}
    return {**entry, "binary": False,
            "content": raw.decode("utf-8", errors="replace")}


def write_file(rel: str, content: str) -> Dict[str, Any]:
    """Create or overwrite a text file, creating parent folders as needed."""
    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
        raise LibraryError("File too large to save through the Library "
                           f"(limit {MAX_FILE_BYTES // 1_000_000}MB)")
    full = resolve(rel)
    if full.suffix == "":
        raise LibraryError("Give the file an extension so its kind is knowable")
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8")
    return _entry(full, rel)


def delete_file(rel: str) -> bool:
    """Remove one file. True if it existed. Directories are never deleted."""
    full = resolve(rel)
    if not full.is_file():
        return False
    full.unlink()
    return True


# --------------------------------------------------------------------------- #
# Past-test snapshots
# --------------------------------------------------------------------------- #
def snapshot_test(run, *, rerun: bool = True) -> Dict[str, Any]:
    """Save a stored backtest run as files: metrics JSON, and the HTML tearsheet.

    The JSON always carries what the database holds (params, stored metrics).
    With ``rerun`` the backtest is re-run deterministically — exactly what the
    report endpoint does — to add the equity curve and the rendered tearsheet;
    a re-run that fails (delisted symbol, network) degrades to the stored
    record plus a warning rather than refusing to save anything.
    """
    stamp = (run.created_at.date().isoformat() if run.created_at else "undated")
    base = f"library/tests/{stamp}-{run.strategy}-{run.id}"
    doc: Dict[str, Any] = {
        "run_id": run.id,
        "strategy": run.strategy,
        "symbols": run.symbols.split(","),
        "start": run.start,
        "end": run.end,
        "params": json.loads(run.params_json or "{}"),
        "metrics": json.loads(run.metrics_json or "{}"),
        "sharpe": run.sharpe,
        "total_return": run.total_return,
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }
    saved: List[Dict[str, Any]] = []
    warnings: List[str] = []
    html: Optional[str] = None
    if rerun:
        try:
            from .backtest.engine import run_backtest
            from .data.provider import get_history, get_price_panel
            from .reports.generator import render_html_report

            prices = get_price_panel(doc["symbols"], run.start, run.end or None)
            result = run_backtest(prices=prices, strategy=run.strategy,
                                  params=doc["params"])
            doc["metrics"] = {**doc["metrics"], **result.metrics}
            doc["equity"] = {d.date().isoformat(): float(v)
                            for d, v in result.equity.items()}
            bench = None
            try:
                b = get_history("SPY", run.start, run.end or None)["close"]
                b = b.reindex(result.equity.index).ffill()
                bench = result.equity.iloc[0] * b / b.iloc[0]
                doc["benchmark_spy"] = {d.date().isoformat(): float(v)
                                        for d, v in bench.items()}
            except Exception:  # noqa: BLE001 - the benchmark is a nicety
                bench = None
            title = f"{run.strategy.upper()} | {run.symbols} | {run.start}..{run.end or 'now'}"
            html = render_html_report(title, result.metrics, result.equity, bench)
        except Exception as exc:  # noqa: BLE001 - degrade to the stored record
            warnings.append(f"Could not re-run for the equity curve/report: {exc}")
    saved.append(write_file(base + ".json", json.dumps(doc, indent=1)))
    if html is not None:
        saved.append(write_file(base + ".html", html))
    return {"saved": saved, "warnings": warnings}
