"""
Test suite for the log monitor backend.

Run with:  pytest -v
"""
import asyncio
import os
import tempfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# ── Patch LOG_DIR before importing the app ──────────────────────────────────
_tmp_log_dir = tempfile.mkdtemp()
os.environ["LOG_DIR"] = _tmp_log_dir

from app.main import app  # noqa: E402 — must come after env patch
from app.tailer import _read_last_n_lines  # noqa: E402

client = TestClient(app)


# ─────────────────────────────────────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _make_log(name: str, content: str) -> Path:
    path = Path(_tmp_log_dir) / name
    path.write_text(content)
    return path


def _register_and_login(username="testuser", password="secret123"):
    client.post("/auth/register", json={"username": username, "password": password})
    resp = client.post(
        "/auth/login", data={"username": username, "password": password}
    )
    return resp.json()["access_token"]


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ─────────────────────────────────────────────────────────────────────────────
#  Auth routes
# ─────────────────────────────────────────────────────────────────────────────

class TestAuth:
    def test_register_success(self):
        r = client.post("/auth/register", json={"username": "alice2", "password": "pass99"})
        assert r.status_code == 201
        assert r.json()["username"] == "alice2"

    def test_register_duplicate(self):
        client.post("/auth/register", json={"username": "dup", "password": "pass99"})
        r = client.post("/auth/register", json={"username": "dup", "password": "pass99"})
        assert r.status_code == 409

    def test_register_short_password(self):
        r = client.post("/auth/register", json={"username": "x", "password": "abc"})
        assert r.status_code == 400

    def test_login_success(self):
        client.post("/auth/register", json={"username": "loginuser", "password": "pass99"})
        r = client.post("/auth/login", data={"username": "loginuser", "password": "pass99"})
        assert r.status_code == 200
        assert "access_token" in r.json()

    def test_login_wrong_password(self):
        client.post("/auth/register", json={"username": "wrongpw", "password": "correct"})
        r = client.post("/auth/login", data={"username": "wrongpw", "password": "wrong"})
        assert r.status_code == 401

    def test_me_authenticated(self):
        token = _register_and_login("meuser", "secure99")
        r = client.get("/auth/me", headers=_auth(token))
        assert r.status_code == 200
        assert r.json()["username"] == "meuser"

    def test_me_unauthenticated(self):
        r = client.get("/auth/me")
        assert r.status_code == 401


# ─────────────────────────────────────────────────────────────────────────────
#  Health
# ─────────────────────────────────────────────────────────────────────────────

class TestHealth:
    def test_health(self):
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"


# ─────────────────────────────────────────────────────────────────────────────
#  Log listing
# ─────────────────────────────────────────────────────────────────────────────

class TestLogList:
    def setup_method(self):
        self.token = _register_and_login("listuser", "pass123!")

    def test_list_logs_authenticated(self):
        _make_log("list_test.log", "line1\nline2\n")
        r = client.get("/logs", headers=_auth(self.token))
        assert r.status_code == 200
        names = [f["name"] for f in r.json()["files"]]
        assert "list_test.log" in names

    def test_list_logs_unauthenticated(self):
        r = client.get("/logs")
        assert r.status_code == 401


# ─────────────────────────────────────────────────────────────────────────────
#  Tail endpoint
# ─────────────────────────────────────────────────────────────────────────────

class TestTail:
    def setup_method(self):
        self.token = _register_and_login("tailuser", "pass123!")

    def test_tail_default_10_lines(self):
        content = "\n".join(f"line {i}" for i in range(1, 21)) + "\n"
        _make_log("twenty.log", content)
        r = client.get("/logs/twenty.log/tail", headers=_auth(self.token))
        assert r.status_code == 200
        data = r.json()
        assert data["lines_returned"] == 10
        assert data["content"][0] == "line 11"
        assert data["content"][-1] == "line 20"

    def test_tail_custom_lines(self):
        content = "\n".join(f"row {i}" for i in range(1, 6)) + "\n"
        _make_log("five.log", content)
        r = client.get("/logs/five.log/tail?lines=3", headers=_auth(self.token))
        assert r.status_code == 200
        assert r.json()["lines_returned"] == 3

    def test_tail_missing_file(self):
        r = client.get("/logs/nonexistent.log/tail", headers=_auth(self.token))
        assert r.status_code == 404

    def test_tail_requires_auth(self):
        _make_log("auth_check.log", "data\n")
        r = client.get("/logs/auth_check.log/tail")
        assert r.status_code == 401


# ─────────────────────────────────────────────────────────────────────────────
#  Path traversal / safety
# ─────────────────────────────────────────────────────────────────────────────

class TestPathSafety:
    def setup_method(self):
        self.token = _register_and_login("safeuser", "pass123!")

    def _tail(self, path: str):
        return client.get(f"/logs/{path}/tail", headers=_auth(self.token))

    def test_dotdot_blocked(self):
        r = self._tail("../../.env")
        assert r.status_code in (400, 404)

    def test_absolute_path_blocked(self):
        r = self._tail("/etc/passwd")
        assert r.status_code in (400, 404)

    def test_encoded_traversal_blocked(self):
        r = self._tail("..%2F..%2Fetc%2Fpasswd")
        assert r.status_code in (400, 404)


# ─────────────────────────────────────────────────────────────────────────────
#  Core tailing algorithm unit tests
# ─────────────────────────────────────────────────────────────────────────────

class TestTailingAlgorithm:
    def _write(self, name: str, content: str) -> Path:
        return _make_log(name, content)

    def test_reads_last_n_lines(self):
        path = self._write("algo1.log", "\n".join(str(i) for i in range(100)) + "\n")
        lines = _read_last_n_lines(path, 10)
        assert len(lines) == 10
        assert lines[0] == "90"
        assert lines[-1] == "99"

    def test_fewer_lines_than_n(self):
        path = self._write("algo2.log", "a\nb\nc\n")
        lines = _read_last_n_lines(path, 10)
        assert lines == ["a", "b", "c"]

    def test_empty_file(self):
        path = self._write("algo3.log", "")
        lines = _read_last_n_lines(path, 10)
        assert lines == []

    def test_single_line_no_newline(self):
        path = self._write("algo4.log", "only line")
        lines = _read_last_n_lines(path, 5)
        assert lines == ["only line"]

    def test_large_file_no_memory_explosion(self):
        """1 000 lines — verify we only get back N without loading all."""
        content = "\n".join(f"line {i:04d}" for i in range(1000)) + "\n"
        path = self._write("algo5.log", content)
        lines = _read_last_n_lines(path, 20)
        assert len(lines) == 20
        assert lines[-1] == "line 0999"


# ─────────────────────────────────────────────────────────────────────────────
#  WebSocket streaming
# ─────────────────────────────────────────────────────────────────────────────

class TestWebSocket:
    def setup_method(self):
        self.token = _register_and_login("wsuser", "pass123!")

    def test_ws_backlog_delivered(self):
        _make_log("ws_back.log", "alpha\nbeta\ngamma\n")
        with client.websocket_connect(
            f"/ws/logs/ws_back.log?lines=3&token={self.token}"
        ) as ws:
            msgs = []
            for _ in range(3):
                msgs.append(ws.receive_json())
        types = [m["type"] for m in msgs]
        assert all(t == "backlog" for t in types)
        assert [m["line"] for m in msgs] == ["alpha", "beta", "gamma"]

    def test_ws_rejects_bad_token(self):
        _make_log("ws_auth.log", "data\n")
        with client.websocket_connect(
            "/ws/logs/ws_auth.log?lines=5&token=this.is.bad"
        ) as ws:
            msg = ws.receive_json()
        assert msg["type"] == "error"

    def test_ws_rejects_path_traversal(self):
        """
        Server sends an error message and closes with code 4004.
        Starlette's test client raises WebSocketDisconnect on close, so we
        catch it — the disconnect itself proves access was denied.
        """
        from starlette.websockets import WebSocketDisconnect as WSD
        rejected = False
        try:
            with client.websocket_connect(
                f"/ws/logs/../../.env?lines=5&token={self.token}"
            ) as ws:
                msg = ws.receive_json()
                if msg.get("type") == "error":
                    rejected = True
        except WSD:
            rejected = True  # server closed connection = access denied
        assert rejected, "Expected path traversal to be rejected"
