# Log Monitor

A backend service for authenticated, real-time streaming of server-side log files over WebSockets — a simplified, authenticated `tail -f` via HTTP/WS.

---

## Quick start

```bash
# 1. Clone and enter
git clone <repo-url>
cd log-monitor

# 2. Create a virtual environment
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment
cp .env.example .env
# Edit .env — at minimum change SECRET_KEY

# 5. Run
uvicorn app.main:app --reload
```

The server starts at `http://localhost:8000`.  
Interactive docs: `http://localhost:8000/docs`

---

## Project structure

```
log-monitor/
├── app/
│   ├── main.py          # FastAPI app, router registration
│   ├── config.py        # Settings from environment variables
│   ├── users.py         # In-memory user store (hashed passwords)
│   ├── auth.py          # JWT creation, validation, FastAPI dependencies
│   ├── path_guard.py    # Path-traversal safety validation
│   ├── tailer.py        # Core tailing algorithm + shared watcher
│   ├── routes_auth.py   # POST /auth/register, /auth/login, GET /auth/me
│   ├── routes_logs.py   # GET /logs, /logs/{file}/tail, /health
│   └── routes_ws.py     # WS /ws/logs/{file}
├── logs/                # Log directory (configurable via LOG_DIR)
│   ├── app.log
│   └── errors.log
├── tests/
│   └── test_api.py      # 25 tests covering all endpoints + algorithm
├── .env.example
├── requirements.txt
└── README.md
```

---

## Environment variables

| Variable                    | Default      | Description                             |
| --------------------------- | ------------ | --------------------------------------- |
| `SECRET_KEY`                | (dev key)    | JWT signing secret — **change in prod** |
| `ALGORITHM`                 | `HS256`      | JWT algorithm                           |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `60`       | Token lifetime                          |
| `LOG_DIR`                   | `./logs`     | Directory the service reads logs from   |
| `TAIL_INTERVAL_SECONDS`     | `0.5`        | How often to poll for new log lines     |

---

## Auth flow

All protected routes require a `Bearer` token in the `Authorization` header.  
WebSocket connections pass the token as a query parameter: `?token=<jwt>`.

### 1. Register

```bash
curl -X POST http://localhost:8000/auth/register \
  -H "Content-Type: application/json" \
  -d '{"username": "alice", "password": "hunter2"}'
```

```json
{"message": "User created", "username": "alice"}
```

### 2. Login

```bash
curl -X POST http://localhost:8000/auth/login \
  -F "username=alice" \
  -F "password=hunter2"
```

```json
{"access_token": "eyJ...", "token_type": "bearer"}
```

### 3. Who am I?

```bash
curl http://localhost:8000/auth/me \
  -H "Authorization: Bearer eyJ..."
```

```json
{"username": "alice"}
```

---

## REST API examples

### Health check (no auth)

```bash
curl http://localhost:8000/health
# {"status": "ok"}
```

### List log files

```bash
curl http://localhost:8000/logs \
  -H "Authorization: Bearer $TOKEN"
```

```json
{
  "log_dir": "/absolute/path/to/logs",
  "files": [
    {"name": "app.log", "size_bytes": 1234, "modified": 1705312050.0},
    {"name": "errors.log", "size_bytes": 256, "modified": 1705312040.0}
  ]
}
```

### Tail a file (last N lines)

```bash
# Default: last 10 lines
curl "http://localhost:8000/logs/app.log/tail" \
  -H "Authorization: Bearer $TOKEN"

# Custom: last 25 lines
curl "http://localhost:8000/logs/app.log/tail?lines=25" \
  -H "Authorization: Bearer $TOKEN"
```

```json
{
  "file": "app.log",
  "lines_requested": 10,
  "lines_returned": 10,
  "content": [
    "2024-01-15 10:05:00 INFO [api] GET /api/products 200 OK (8ms)",
    "..."
  ]
}
```

### Rejected path traversal attempts

```bash
curl "http://localhost:8000/logs/../../.env/tail" \
  -H "Authorization: Bearer $TOKEN"
# 400 Bad Request: "Access denied: '../../.env' escapes the log directory"

curl "http://localhost:8000/logs//etc/passwd/tail" \
  -H "Authorization: Bearer $TOKEN"
# 400 or 404
```

---

## WebSocket connection

```
ws://localhost:8000/ws/logs/{file_name}?lines=10&token=<jwt>
```

Parameters:

| Parameter | Required | Default | Description                        |
| --------- | -------- | ------- | ---------------------------------- |
| `token`   | yes      | —       | Valid JWT                          |
| `lines`   | no       | `10`    | Backlog lines to send on connect   |

### Message format

Each message is a JSON object:

```jsonc
// Historical lines sent immediately on connect
{"type": "backlog", "line": "2024-01-15 10:00:01 INFO [main] Starting up"}

// New lines as they are appended
{"type": "live", "line": "2024-01-15 10:08:00 INFO [api] POST /api/events 201"}

// Keepalive (every 5 s of silence)
{"type": "ping"}

// Error (auth failure, bad path, etc.) — server then closes
{"type": "error", "detail": "Access denied: '../../.env' escapes the log directory"}
```

### Python client example

```python
import asyncio, json, websockets

TOKEN = "eyJ..."  # obtain from /auth/login

async def stream():
    uri = f"ws://localhost:8000/ws/logs/app.log?lines=10&token={TOKEN}"
    async with websockets.connect(uri) as ws:
        async for raw in ws:
            msg = json.loads(raw)
            if msg["type"] in ("backlog", "live"):
                print(f"[{msg['type']:7}] {msg['line']}")

asyncio.run(stream())
```

### wscat example

```bash
npm install -g wscat
wscat -c "ws://localhost:8000/ws/logs/app.log?lines=5&token=$TOKEN"
```

---

## How to simulate log writes

In one terminal, start the server and open a WebSocket to `app.log`.  
In another terminal, append lines to trigger live streaming:

```bash
# Single line
echo "$(date '+%Y-%m-%d %H:%M:%S') INFO [test] Hello world" >> logs/app.log

# Continuous stream (one line per second)
while true; do
  echo "$(date '+%Y-%m-%d %H:%M:%S') INFO [sim] heartbeat" >> logs/app.log
  sleep 1
done

# Burst
for i in $(seq 1 20); do
  echo "$(date '+%Y-%m-%d %H:%M:%S') DEBUG [sim] event $i" >> logs/app.log
done

# Simulate truncation (log rotation without rename)
> logs/app.log

# Simulate file rotation (rename + new file)
mv logs/app.log logs/app.log.1
echo "$(date '+%Y-%m-%d %H:%M:%S') INFO [main] Rotated" > logs/app.log
```

---

## Log monitoring algorithm

### Overview

The service implements two distinct operations:

1. **Initial backlog** — read the last N lines efficiently without loading the file
2. **Live tail** — detect and stream only newly appended bytes

### Last-N-lines reverse scan (no full load)

Reading the last N lines from a potentially large file is done by seeking backwards:

```
seek to EOF
while lines_found <= N and pos > 0:
    pos -= min(CHUNK_SIZE, pos)          # step back 8 KB
    seek to pos
    chunk = read(CHUNK_SIZE) + remainder # accumulate rightward fragments
    parts = chunk.split('\n')
    remainder = parts[0]                 # left edge is incomplete
    lines_found = parts[1:] + lines_found
if remainder: prepend it
return lines_found[-N:]
```

This is O(N × avg_line_length) in I/O, not O(file_size). A 1 GB log yields the last 10 lines in a single 8 KB read.

### Append detection via offset tracking

After sending the backlog, the server records the file's current byte offset (EOF position).  
A background coroutine polls `os.stat()` every `TAIL_INTERVAL_SECONDS` (default 0.5 s):

```
new_size = stat(path).st_size
if new_size > saved_offset:
    seek to saved_offset
    raw = read(new_size - saved_offset)
    saved_offset = new_size
    broadcast new lines
```

No OS file-watcher (inotify/kqueue/FSEvents) is used — just polling. This avoids platform-specific APIs and is sufficient for most log rates.

### Partial-line writes

If new content does not end with `\n`, the trailing fragment is an incomplete line being written by another process. It is held in a per-file `partial` buffer and prepended to the next read. This ensures no half-lines are broadcast.

### File truncation

If `stat().st_size < saved_offset`, the file was truncated (e.g., `> logfile` or `truncate`).  
The offset is reset to 0 and reading resumes from the beginning of the new content.

### File rotation (rename + new file)

The OS inode is recorded alongside the offset. On every poll:

```
if stat(path).st_ino != saved_inode:
    # file was rotated — a new file now exists under the same path
    reset offset to 0
    update saved_inode
```

The new file's content is then tailed as normal. The old (renamed) file is no longer monitored.

### Shared watcher — one watcher per file

Creating one file-polling goroutine per connected client would waste CPU, especially with N clients watching the same file.

Instead, `LogWatcher.get(path)` is a factory that returns a singleton `LogWatcher` per file path, protected by an `asyncio.Lock`. Each WebSocket client subscribes to the watcher via an `asyncio.Queue`. The watcher's single poll loop calls `queue.put(line)` for every subscriber atomically.

When the last subscriber disconnects, the watcher cancels its poll task and removes itself from the registry, freeing resources.

```
Client A ──┐
Client B ──┼──► LogWatcher(app.log) ──► asyncio poll loop
Client C ──┘         │
                      └──► Queue A → send to WS A
                      └──► Queue B → send to WS B
                      └──► Queue C → send to WS C
```

---

## Running the tests

```bash
pytest -v
```

All 25 tests cover:

- Auth: register, duplicate, short password, login, wrong password, `/auth/me`
- Health check
- Log listing (auth required)
- Tail endpoint (default/custom N, missing file, auth required)
- Path traversal: `../../.env`, `/etc/passwd`, URL-encoded `%2F`
- Tailing algorithm: last-N, fewer-than-N, empty file, no-newline, large file
- WebSocket: backlog delivery, bad token rejection, path traversal rejection

---

## Known limitations

1. **In-memory user store** — users are lost on restart. Replace with SQLite/Postgres for production.
2. **Polling, not inotify** — 0.5 s latency is acceptable for log monitoring; for sub-100 ms latency use `inotify` (Linux) or `kqueue` (macOS).
3. **No log-rotation drain** — when a file is rotated we immediately start watching the new file. Lines written to the old file after the rename but before the poll tick are not delivered.
4. **Single process** — the shared watcher registry is in-process memory. A multi-worker deployment (e.g. `uvicorn --workers 4`) requires an external pub/sub (Redis Streams, etc.) to coordinate watchers across processes.
5. **No TLS** — run behind a reverse proxy (nginx, Caddy) for production HTTPS/WSS.
6. **Plaintext token in WS URL** — the JWT appears in server access logs. TLS mitigates interception; for higher security consider a short-lived one-time ticket mechanism.
7. **Large N backlog** — requesting `lines=100000` will read a large portion of the file into memory. The `ge=1, le=10000` query constraint limits this, but very long lines can still produce large payloads.
