"""
WebSocket endpoint: /ws/logs/{file_name}?lines=10&token=<jwt>

Protocol
--------
1. Client connects with a valid JWT in the `token` query parameter.
2. Server immediately sends the last `lines` lines as individual JSON messages.
3. Server then continuously streams newly appended lines.
4. If the client disconnects the server cleans up the subscription.

Each message is a JSON object:
  {"type": "backlog", "line": "..."}   – historical lines sent at connect time
  {"type": "live",    "line": "..."}   – newly appended lines
  {"type": "error",   "detail": "..."}  – auth / path errors
"""

import asyncio
import json

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.auth import decode_token
from app.config import LOG_DIR, TAIL_INTERVAL_SECONDS
from app.path_guard import safe_log_path
from app.tailer import LogWatcher, _read_last_n_lines
from app.users import get_user

router = APIRouter(tags=["websocket"])


@router.websocket("/ws/logs/{file_name}")
async def ws_log_stream(
    websocket: WebSocket,
    file_name: str,
    lines: int = Query(default=10, ge=1, le=10000),
    token: str = Query(...),
):
    await websocket.accept()

    # ── Auth ────────────────────────────────────────────────────────────────
    try:
        payload = decode_token(token)
        username = payload.get("sub")
        user = get_user(username)
        if not user:
            await websocket.send_text(
                json.dumps({"type": "error", "detail": "User not found"})
            )
            await websocket.close(code=4001)
            return
    except Exception as exc:
        await websocket.send_text(
            json.dumps({"type": "error", "detail": str(exc)})
        )
        await websocket.close(code=4001)
        return

    # ── Path safety ─────────────────────────────────────────────────────────
    try:
        path = safe_log_path(file_name)
    except Exception as exc:
        await websocket.send_text(
            json.dumps({"type": "error", "detail": str(exc)})
        )
        await websocket.close(code=4004)
        return

    # ── Backlog: last N lines ────────────────────────────────────────────────
    backlog = _read_last_n_lines(path, lines)
    for line in backlog:
        await websocket.send_text(json.dumps({"type": "backlog", "line": line}))

    # ── Subscribe to shared file watcher ────────────────────────────────────
    watcher = await LogWatcher.get(path, poll_interval=TAIL_INTERVAL_SECONDS)
    sid, queue = watcher.subscribe()

    try:
        while True:
            # Use asyncio.wait_for so we can also detect disconnects promptly
            try:
                line = await asyncio.wait_for(queue.get(), timeout=5.0)
                await websocket.send_text(json.dumps({"type": "live", "line": line}))
            except asyncio.TimeoutError:
                # Send a ping to detect dead connections
                try:
                    await websocket.send_text(json.dumps({"type": "ping"}))
                except Exception:
                    break
    except WebSocketDisconnect:
        pass
    finally:
        watcher.unsubscribe(sid)
