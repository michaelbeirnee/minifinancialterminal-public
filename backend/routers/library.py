"""The Library endpoints: list, preview, save, delete, and past-test snapshots.

Auth is the usual bearer token. The store is a pair of plain directories in
the repo (see backend.library) — the same tree the embedded JupyterLab and
VS Code tabs are rooted at — so files are shared between accounts the same
way the repo is. Only the past-test snapshot is owner-scoped: it will only
save runs the caller owns, because that is what the history list shows.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import library
from ..auth import get_current_user
from ..database import get_db
from ..models import BacktestRun, User

router = APIRouter(prefix="/api/library", tags=["library"])


class SaveRequest(BaseModel):
    path: str = Field(..., max_length=512)
    content: str


class PathRequest(BaseModel):
    path: str = Field(..., max_length=512)


@router.get("/files")
def list_files(_: User = Depends(get_current_user)) -> dict:
    """Every file under the Library roots, newest first."""
    return {"files": library.list_files(), "roots": list(library.ROOTS),
            "limit": library.MAX_LIST}


@router.get("/file")
def read_file(path: str, _: User = Depends(get_current_user)) -> dict:
    """One file's content for preview (binary files report themselves)."""
    try:
        return library.read_file(path)
    except library.LibraryError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/download")
def download(path: str, _: User = Depends(get_current_user)) -> FileResponse:
    """The raw file, as a download."""
    try:
        full = library.resolve(path)
    except library.LibraryError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not full.is_file():
        raise HTTPException(status_code=404, detail=f"No such file: {path}")
    return FileResponse(full, filename=full.name)


@router.post("/save")
def save(payload: SaveRequest, _: User = Depends(get_current_user)) -> dict:
    """Create or overwrite a text file under a Library root."""
    try:
        return library.write_file(payload.path, payload.content)
    except library.LibraryError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/delete")
def delete(payload: PathRequest, _: User = Depends(get_current_user)) -> dict:
    """Remove one file. ``deleted`` is False when it did not exist."""
    try:
        return {"deleted": library.delete_file(payload.path)}
    except library.LibraryError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/tests/{run_id}")
def snapshot_test(run_id: int, current: User = Depends(get_current_user),
                  db: Session = Depends(get_db)) -> dict:
    """Save one of the caller's past tests as files under library/tests/."""
    run = (
        db.query(BacktestRun)
        .filter(BacktestRun.id == run_id, BacktestRun.owner_id == current.id)
        .first()
    )
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    try:
        return library.snapshot_test(run)
    except library.LibraryError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
