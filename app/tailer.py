"""
Log tailing engine.

Design
------
Instead of spawning one OS file-watcher per client (expensive), we use a
single shared LogWatcher per log file.  Multiple WebSocket clients subscribe
to that watcher and receive lines through asyncio.Queue objects.

Algorithm: reverse-scan for last-N lines
-----------------------------------------
To read the last N lines without loading the whole file we seek to the end
and walk backwards in fixed-size chunks, counting newlines until we have N.
This is O(N * avg_line_length) in I/O, not O(file_size).

Append detection: offset tracking
-----------------------------------
After sending the backlog we remember the file's byte offset (seek position).
On each poll tick we stat the file; if the size has grown we read from the
saved offset to EOF, split on newlines and broadcast each complete line.

Partial-line writes
--------------------
If the last byte of new content is NOT '\n' the last fragment is not a
complete line yet.  We keep it in a per-file "partial" buffer and prepend
it to the next read so we never broadcast a split line.

File truncation
----------------
If the new file size is *smaller* than our saved offset the file was truncated
(log rotation, manual clear, etc.).  We reset the offset to 0 and re-read
from the beginning.

File rotation (external rename + new file)
-------------------------------------------
inode tracking: on every poll we compare the file's current inode with the
one we opened.  If they differ, the file was rotated and a new file exists
under the same name.  We re-open the new file, read its backlog, and continue.

Shared watcher
--------------
LogWatcher.get() is a factory that returns the singleton watcher for a given
path.  When the last subscriber disconnects the watcher stops its poll loop
and is removed from the registry so resources are freed.
"""

import asyncio
import os
from collections import defaultdict
from pathlib import Path

# --------------------------------------------------------------------------- #
#  Registry of active watchers  (path -> LogWatcher)                          #
# --------------------------------------------------------------------------- #
_watchers: dict[str, "LogWatcher"] = {}
_watchers_lock = asyncio.Lock()

CHUNK_SIZE = 8192  # bytes read per backward-scan chunk


def _read_last_n_lines(path: Path, n: int) -> list[str]:
    """
    Return up to *n* complete lines from the tail of the file.
    Does NOT load the whole file into memory.
    Returns an empty list if the file is empty or missing.
    """
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)  # seek to end
            file_size = fh.tell()
            if file_size == 0:
                return []

            lines_found: list[bytes] = []
            remainder = b""
            pos = file_size

            while pos > 0 and len(lines_found) <= n + 1:
                chunk_size = min(CHUNK_SIZE, pos)
                pos -= chunk_size
                fh.seek(pos)
                chunk = fh.read(chunk_size) + remainder

                # Split on newlines; rightmost fragment is incomplete
                parts = chunk.split(b"\n")
                remainder = parts[0]  # may be incomplete at the left edge
                # parts[1:] are complete lines (in reverse order from right)
                lines_found = parts[1:] + lines_found

            # Include any leading remainder as the very first line
            if remainder:
                lines_found = [remainder] + lines_found

            # Decode and filter blanks (trailing newlines produce empty parts)
            decoded = []
            for raw in lines_found:
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line:
                    decoded.append(line)

            # Trim to last N
            return decoded[-n:] if len(decoded) > n else decoded

    except FileNotFoundError:
        return []


class LogWatcher:
    """Polls a single log file and broadcasts new lines to all subscribers."""

    def __init__(self, path: Path, poll_interval: float = 0.5):
        self.path = path
        self.poll_interval = poll_interval

        self._subscribers: dict[int, asyncio.Queue] = {}
        self._sub_id_counter = 0
        self._task: asyncio.Task | None = None

        # Offset tracking
        self._offset: int = 0
        self._inode: int | None = None
        self._partial: str = ""  # incomplete line buffer

        # Initialise offset to end-of-file so we only broadcast *new* lines
        self._init_offset()

    # ----------------------------------------------------------------------- #
    #  Factory                                                                 #
    # ----------------------------------------------------------------------- #

    @classmethod
    async def get(cls, path: Path, poll_interval: float = 0.5) -> "LogWatcher":
        async with _watchers_lock:
            key = str(path)
            if key not in _watchers:
                watcher = cls(path, poll_interval)
                _watchers[key] = watcher
                watcher._start()
            return _watchers[key]

    # ----------------------------------------------------------------------- #
    #  Public API                                                              #
    # ----------------------------------------------------------------------- #

    def subscribe(self) -> tuple[int, asyncio.Queue]:
        self._sub_id_counter += 1
        sid = self._sub_id_counter
        q: asyncio.Queue = asyncio.Queue()
        self._subscribers[sid] = q
        return sid, q

    def unsubscribe(self, sid: int) -> None:
        self._subscribers.pop(sid, None)
        if not self._subscribers:
            self._stop()

    # ----------------------------------------------------------------------- #
    #  Internal                                                                #
    # ----------------------------------------------------------------------- #

    def _init_offset(self) -> None:
        try:
            stat = os.stat(self.path)
            self._offset = stat.st_size
            self._inode = stat.st_ino
        except FileNotFoundError:
            self._offset = 0
            self._inode = None

    def _start(self) -> None:
        self._task = asyncio.create_task(self._poll_loop())

    def _stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        _watchers.pop(str(self.path), None)

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(self.poll_interval)
            try:
                await self._poll_once()
            except Exception:
                pass  # keep the loop alive even on transient errors

    async def _poll_once(self) -> None:
        try:
            stat = os.stat(self.path)
        except FileNotFoundError:
            return  # file vanished; wait for it to come back

        new_size = stat.st_size
        new_inode = stat.st_ino

        # ── Rotation: inode changed ────────────────────────────────────────
        if self._inode is not None and new_inode != self._inode:
            self._offset = 0
            self._partial = ""
            self._inode = new_inode

        # ── Truncation: file got smaller ───────────────────────────────────
        if new_size < self._offset:
            self._offset = 0
            self._partial = ""

        # ── Nothing new ────────────────────────────────────────────────────
        if new_size == self._offset:
            self._inode = new_inode
            return

        # ── Read new bytes ─────────────────────────────────────────────────
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self._offset)
                raw = fh.read(new_size - self._offset)
        except FileNotFoundError:
            return

        self._offset = new_size
        self._inode = new_inode

        text = self._partial + raw.decode("utf-8", errors="replace")

        # Split into lines; keep any trailing partial line for the next poll
        if text.endswith("\n"):
            lines = text.splitlines()
            self._partial = ""
        else:
            parts = text.splitlines()
            self._partial = parts[-1] if parts else ""
            lines = parts[:-1]

        for line in lines:
            if line:
                await self._broadcast(line)

    async def _broadcast(self, line: str) -> None:
        for q in list(self._subscribers.values()):
            await q.put(line)
