from __future__ import annotations

import asyncio
import base64
import json
import logging
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import config

log = logging.getLogger("faith.store")

EMPTY_DATA: dict = {"version": 1, "keys": {}}


class StoreError(RuntimeError):
    pass


def _gh_reason(payload: dict | None) -> str:
    if isinstance(payload, dict):
        message = payload.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()[:160]
    return ""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


class GitHubStore:
    """Key data lives in one JSON file on GitHub, read/written via Contents API."""

    def __init__(
        self,
        repo: str,
        branch: str,
        path: str,
        token: str,
        local_fallback: Path,
    ) -> None:
        self.repo = repo
        self.branch = branch
        self.path = path
        self.token = token
        self.local_fallback = local_fallback
        self._lock = asyncio.Lock()
        self._cache: dict | None = None
        self._sha: str | None = None

    @property
    def remote(self) -> bool:
        return bool(self.token)

    def _url(self) -> str:
        return f"https://api.github.com/repos/{self.repo}/contents/{self.path}"

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "faithbot/1.0",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def _request_sync(
        self, method: str, url: str, body: dict | None = None
    ) -> tuple[int, dict | None]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers=self._headers())
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return resp.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw) if raw else None
            except ValueError:
                payload = None
            return exc.code, payload

    async def _load_remote(self) -> dict:
        status, payload = await asyncio.to_thread(
            self._request_sync,
            "GET",
            f"{self._url()}?ref={self.branch}",
        )
        if status == 404:
            self._sha = None
            return {"version": 1, "keys": {}}
        if status != 200 or not isinstance(payload, dict):
            reason = _gh_reason(payload)
            raise StoreError(
                f"GitHub load failed ({status})" + (f": {reason}" if reason else "")
            )
        self._sha = payload.get("sha")
        encoded = payload.get("content", "")
        try:
            raw = base64.b64decode(encoded)
            data = json.loads(raw.decode("utf-8")) if raw.strip() else {"version": 1, "keys": {}}
        except (ValueError, UnicodeDecodeError) as exc:
            raise StoreError("GitHub data file is not valid JSON") from exc
        if not isinstance(data, dict):
            raise StoreError("GitHub data file has an invalid shape")
        data.setdefault("version", 1)
        data.setdefault("keys", {})
        return data

    async def _save_remote(self, data: dict) -> None:
        text = json.dumps(data, indent=2, sort_keys=True)
        body: dict = {
            "message": f"faith keys update {_now_iso()}",
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
            "branch": self.branch,
        }
        if self._sha:
            body["sha"] = self._sha
        status, payload = await asyncio.to_thread(
            self._request_sync, "PUT", self._url(), body
        )
        if status in (200, 201) and isinstance(payload, dict):
            content = payload.get("content") or {}
            self._sha = content.get("sha") or self._sha
            return
        reason = _gh_reason(payload)
        raise StoreError(
            f"GitHub save failed ({status})" + (f": {reason}" if reason else "")
        )

    def _load_local(self) -> dict:
        if not self.local_fallback.exists():
            return {"version": 1, "keys": {}}
        try:
            data = json.loads(self.local_fallback.read_text("utf-8"))
        except (OSError, ValueError):
            return {"version": 1, "keys": {}}
        if not isinstance(data, dict):
            return {"version": 1, "keys": {}}
        data.setdefault("version", 1)
        data.setdefault("keys", {})
        return data

    def _save_local(self, data: dict) -> None:
        self.local_fallback.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.local_fallback.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), "utf-8")
        tmp.replace(self.local_fallback)

    async def load(self) -> dict:
        if not self.remote:
            if self._cache is None:
                self._cache = self._load_local()
            return self._cache
        if self._cache is None:
            self._cache = await self._load_remote()
        return self._cache

    async def refresh(self) -> dict:
        if not self.remote:
            self._cache = self._load_local()
            return self._cache
        self._cache = await self._load_remote()
        return self._cache

    async def update(self, mutator):
        """Run mutator(data) -> (result, changed) under a lock; persist if changed."""
        async with self._lock:
            data = await self.refresh()
            result, changed = mutator(data)
            if not changed:
                return result
            if self.remote:
                for attempt in range(2):
                    try:
                        await self._save_remote(data)
                        break
                    except StoreError:
                        if attempt == 1:
                            raise
                        data = await self._load_remote()
                        data.setdefault("version", 1)
                        data.setdefault("keys", {})
                        result, changed = mutator(data)
                        if not changed:
                            return result
            else:
                self._save_local(data)
            self._cache = data
            return result
