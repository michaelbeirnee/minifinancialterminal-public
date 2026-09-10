"""The embedded-tools endpoints: status, start, stop for JupyterLab / VS Code.

Auth is the usual bearer token. The servers themselves are then reached by the
browser directly (an iframe on their local port), each under its own auth:
Jupyter a per-start random token, VS Code nothing but a 127.0.0.1 bind — which
is why, like the playground, the surface is off unless this is a local run or
``MFT_LAB_ENABLED=true`` was set deliberately.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException

from ..auth import get_current_user
from ..config import settings
from ..lab import LabError, manager
from ..models import User

router = APIRouter(prefix="/api/lab", tags=["lab"])


def _require_enabled() -> None:
    if not settings.lab_on:
        raise HTTPException(
            status_code=403,
            detail="The embedded tools are switched off on this deployment. They run "
                   "servers as the API's own user, so they are disabled when "
                   "MFT_DEBUG=false unless MFT_LAB_ENABLED=true is set deliberately.",
        )


def _tool_or_404(tool: str):
    if tool not in manager.tools:
        raise HTTPException(status_code=404, detail=f"No such tool: {tool}")
    return tool


@router.get("/status")
def status(_: User = Depends(get_current_user)) -> Dict[str, Any]:
    """Whether the lab is on, and each tool's install/run state."""
    return {"enabled": settings.lab_on, "tools": manager.status()}


@router.post("/{tool}/start")
def start(tool: str, _: User = Depends(get_current_user)) -> Dict[str, Any]:
    """Start (or adopt) the tool's local server; returns its fresh status."""
    _require_enabled()
    try:
        return manager.start(_tool_or_404(tool))
    except LabError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/{tool}/stop")
def stop(tool: str, _: User = Depends(get_current_user)) -> Dict[str, Any]:
    """Stop the tool's server. ``stopped`` is False when none was running."""
    _require_enabled()
    return {"stopped": manager.stop(_tool_or_404(tool))}
