"""
Path safety: ensure clients can only access files inside LOG_DIR.
Prevents path traversal attacks like ../../.env, /etc/passwd, etc.
"""
from pathlib import Path
from fastapi import HTTPException

from app.config import LOG_DIR


def safe_log_path(file_name: str) -> Path:
    """
    Resolve *file_name* relative to LOG_DIR and verify the result
    stays within LOG_DIR.  Raises 400 on unsafe input, 404 if missing.
    """
    # Resolve LOG_DIR itself first (handles symlinks in the base dir)
    base = LOG_DIR.resolve()

    # Build the candidate path and fully resolve it (follows all symlinks,
    # collapses .., etc.) so we get the real absolute path.
    try:
        candidate = (base / file_name).resolve()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid file path")

    # The resolved path must start with the resolved base
    try:
        candidate.relative_to(base)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Access denied: '{file_name}' escapes the log directory",
        )

    if not candidate.exists():
        raise HTTPException(status_code=404, detail=f"Log file '{file_name}' not found")

    if not candidate.is_file():
        raise HTTPException(status_code=400, detail=f"'{file_name}' is not a file")

    return candidate
