import os
from fastapi import APIRouter, Depends, Query

from app.auth import get_current_user
from app.config import LOG_DIR
from app.path_guard import safe_log_path
from app.tailer import _read_last_n_lines

router = APIRouter(tags=["logs"])


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/logs")
def list_logs(_: dict = Depends(get_current_user)):
    """Return all .log files in the configured log directory."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    files = []
    for entry in sorted(LOG_DIR.iterdir()):
        if entry.is_file():
            stat = entry.stat()
            files.append({
                "name": entry.name,
                "size_bytes": stat.st_size,
                "modified": stat.st_mtime,
            })
    return {"log_dir": str(LOG_DIR), "files": files}


@router.get("/logs/{file_name}/tail")
def tail_log(
    file_name: str,
    lines: int = Query(default=10, ge=1, le=10000),
    _: dict = Depends(get_current_user),
):
    """Return the last *lines* lines of *file_name*."""
    path = safe_log_path(file_name)
    last_lines = _read_last_n_lines(path, lines)
    return {
        "file": file_name,
        "lines_requested": lines,
        "lines_returned": len(last_lines),
        "content": last_lines,
    }
