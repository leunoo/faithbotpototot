from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import auth
import config
import eventlog
import runtime
from store import StoreError

log = logging.getLogger("faith.http")

HEALTH_PATHS = {"/", "/health", "/healthz", "/ping"}
AUTH_PATH = "/api/v1/auth"
CHECK_PATH = "/api/v1/check"
STATUS_PATH = "/api/v1/status"

_attempts: dict[str, list[float]] = {}


def _rate_limited(bucket: str) -> bool:
    now = time.monotonic()
    stamps = [s for s in _attempts.get(bucket, []) if now - s < config.AUTH_WINDOW_SECONDS]
    if len(stamps) >= config.AUTH_MAX_PER_WINDOW:
        _attempts[bucket] = stamps
        return True
    stamps.append(now)
    _attempts[bucket] = stamps
    if len(_attempts) > 2048:
        for k in list(_attempts):
            kept = [s for s in _attempts[k] if now - s < config.AUTH_WINDOW_SECONDS]
            if kept:
                _attempts[k] = kept
            else:
                _attempts.pop(k, None)
    return False


class ApiHandler(BaseHTTPRequestHandler):
    server_version = "FaithAuthHTTP/1.0"
    server: "ApiServer"

    def _path(self) -> str:
        return self.path.split("?", 1)[0]

    def _client_ip(self) -> str:
        forwarded = self.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[-1].strip()
        return self.client_address[0]

    def _send(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_ok(self, include_body: bool) -> None:
        body = b"ok\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if include_body:
            self.end_headers()
            self.wfile.write(body)
        else:
            self.end_headers()

    def _read_json(self) -> dict:
        raw_len = self.headers.get("Content-Length", "")
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Content-Length is required.") from exc
        if not 0 < length <= config.MAX_REQUEST_BYTES:
            raise ValueError("Request body is invalid.")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError("Body must be valid JSON.") from exc
        if not isinstance(payload, dict):
            raise ValueError("Body must be a JSON object.")
        return payload

    def _run(self, coro):
        future = asyncio.run_coroutine_threadsafe(coro, self.server.loop)
        return future.result(timeout=25)

    @staticmethod
    def _hwid_fp(raw_hwid: object) -> str:
        hwid = auth.normalize_hwid(raw_hwid)
        if hwid is None:
            return "—"
        return auth.fingerprint_hwid(auth.hash_hwid(hwid))

    def _log_auth(
        self,
        status: int,
        body: dict,
        key: str,
        raw_hwid: object,
        ip: str,
    ) -> None:
        fp = self._hwid_fp(raw_hwid)
        masked = f"`{auth.key_prefix(key)}`" if key else "`—`"
        if status == 200:
            expires = "Lifetime" if body.get("lifetime") else (body.get("expires_at") or "—")
            eventlog.fire(
                "login",
                "Login",
                fields=[
                    ("Key", masked, True),
                    ("Plan", str(body.get("plan")), True),
                    ("Expires", expires, True),
                    ("Device", fp, True),
                    ("Resets left", str(body.get("resets_left")), True),
                    ("IP", ip, True),
                    ("Result", str(body.get("message") or "Key active."), False),
                ],
            )
            return
        code = str(body.get("code", "error"))
        kind = "crack" if code in ("invalid_key", "bad_hwid", "rate_limited") else "login_fail"
        eventlog.fire(
            kind,
            "Failed Login",
            fields=[
                ("Key", masked, True),
                ("Code", code, True),
                ("Device", fp, True),
                ("IP", ip, True),
                ("Reason", str(body.get("message") or ""), False),
            ],
        )

    def _auth(self, payload: dict, ip: str) -> tuple[int, dict]:
        raw_key = str(payload.get("key", ""))
        key = auth.normalize_key(raw_key)
        raw_hwid = payload.get("hwid")
        if _rate_limited(f"ip:{ip}") or (key and _rate_limited(f"key:{key}")):
            eventlog.fire(
                "crack",
                "Failed Login",
                fields=[
                    ("Key", f"`{auth.key_prefix(key)}`" if key else "`—`", True),
                    ("Code", "rate_limited", True),
                    ("Device", self._hwid_fp(raw_hwid), True),
                    ("IP", ip, True),
                    ("Reason", "Too many attempts", False),
                ],
            )
            return 429, {"ok": False, "valid": False, "code": "rate_limited", "message": "Too many attempts. Try again shortly."}

        def mutate(data: dict):
            status, body, changed = auth.authorize(data, raw_key, raw_hwid)
            return (status, body), changed

        status, body = self._run(runtime.store().update(mutate))
        self._log_auth(status, body, key, raw_hwid, ip)
        return status, body

    def _check(self, payload: dict, ip: str) -> tuple[int, dict]:
        raw_key = str(payload.get("key", ""))
        key = auth.normalize_key(raw_key)
        data = self._run(runtime.store().refresh())
        status, body = auth.check_key(data, raw_key)
        masked = f"`{auth.key_prefix(key)}`" if key else "`—`"
        if status == 200:
            eventlog.fire(
                "check",
                "Key Check",
                fields=[
                    ("Key", masked, True),
                    ("Plan", str(body.get("plan")), True),
                    ("Expires", "Lifetime" if body.get("lifetime") else (body.get("expires_at") or "—"), True),
                    ("IP", ip, True),
                ],
            )
        else:
            code = str(body.get("code", "error"))
            eventlog.fire(
                "crack" if code == "invalid_key" else "login_fail",
                "Failed Key Check",
                fields=[
                    ("Key", masked, True),
                    ("Code", code, True),
                    ("IP", ip, True),
                    ("Reason", str(body.get("message") or ""), False),
                ],
            )
        return status, body

    def _status(self) -> tuple[int, dict]:
        data = self._run(runtime.store().refresh())
        keys = data.get("keys", {})
        now = datetime.now(UTC)
        active = sum(
            1
            for rec in keys.values()
            if rec.get("status") == "active" and not auth.is_expired(rec, now)
        )
        return 200, {
            "ok": True,
            "service": "faith-auth",
            "keys_total": len(keys),
            "keys_active": active,
            "storage": "github" if runtime.store().remote else "local",
            "time": now.isoformat(),
        }

    def do_GET(self) -> None:
        path = self._path()
        if path in HEALTH_PATHS:
            self._send_ok(True)
            return
        if path == STATUS_PATH:
            try:
                status, body = self._status()
            except Exception as exc:
                log.exception("status failed")
                eventlog.fire(
                    "error",
                    "Status Endpoint Error",
                    fields=[
                        ("Error", f"{type(exc).__name__}: {exc}", False),
                        ("IP", self._client_ip(), True),
                    ],
                )
                status, body = 503, {"ok": False, "code": "storage_unavailable"}
            self._send(status, body)
            return
        self._send(404, {"ok": False, "code": "not_found"})

    def do_HEAD(self) -> None:
        if self._path() in HEALTH_PATHS:
            self._send_ok(False)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        path = self._path()
        ip = self._client_ip()
        if path not in (AUTH_PATH, CHECK_PATH):
            eventlog.fire(
                "api",
                "Unknown API Endpoint",
                fields=[("Path", path[:200], True), ("IP", ip, True)],
            )
            self._send(404, {"ok": False, "code": "not_found"})
            return
        try:
            payload = self._read_json()
        except ValueError as exc:
            eventlog.fire(
                "api",
                "Bad API Request",
                fields=[
                    ("Path", path, True),
                    ("IP", ip, True),
                    ("Error", str(exc), False),
                ],
            )
            self._send(400, {"ok": False, "valid": False, "code": "bad_request", "message": str(exc)})
            return
        try:
            if path == AUTH_PATH:
                status, body = self._auth(payload, ip)
            else:
                status, body = self._check(payload, ip)
        except concurrent.futures.TimeoutError:
            eventlog.fire(
                "error",
                "API Timeout",
                fields=[("Path", path, True), ("IP", ip, True)],
            )
            self._send(504, {"ok": False, "valid": False, "code": "timeout", "message": "Auth timed out. Retry."})
            return
        except StoreError as exc:
            log.exception("storage failure")
            eventlog.fire(
                "error",
                "Storage Unavailable",
                fields=[("Path", path, True), ("IP", ip, True), ("Error", str(exc), False)],
            )
            self._send(503, {"ok": False, "valid": False, "code": "storage_unavailable", "message": "Auth service unavailable. Retry."})
            return
        except Exception as exc:
            log.exception("api failure")
            eventlog.fire(
                "error",
                "API Error",
                fields=[
                    ("Path", path, True),
                    ("IP", ip, True),
                    ("Error", f"{type(exc).__name__}: {exc}"[:1000], False),
                ],
            )
            self._send(500, {"ok": False, "valid": False, "code": "server_error", "message": "Auth service error. Retry."})
            return
        self._send(status, body)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Allow", "POST, GET, HEAD, OPTIONS")
        self.end_headers()

    def log_message(self, fmt: str, *args: object) -> None:
        return


class ApiServer(ThreadingHTTPServer):
    daemon_threads = True
    loop: asyncio.AbstractEventLoop


def start_server() -> ApiServer | None:
    raw = os.getenv("PORT", "").strip()
    if not raw:
        return None
    port = int(raw)
    if not 0 <= port <= 65535:
        raise RuntimeError("PORT must be 0..65535")
    server = ApiServer(("0.0.0.0", port), ApiHandler)
    server.loop = asyncio.get_running_loop()
    thread = threading.Thread(target=server.serve_forever, name="faith-http", daemon=True)
    thread.start()
    log.info("HTTP API + health listening on 0.0.0.0:%s", server.server_address[1])
    return server


def stop_server(server: ApiServer | None) -> None:
    if server is None:
        return
    server.shutdown()
    server.server_close()
