from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.request

import config

log = logging.getLogger("faith.releases")

CACHE_TTL_SECONDS = 60
_cache: tuple[float, dict | None] = (0.0, None)


def _pick_asset(release: dict) -> tuple[str, str]:
    """Return (download_url, file_name) from a GitHub release payload."""
    html_url = str(release.get("html_url") or "")
    assets = [a for a in (release.get("assets") or []) if isinstance(a, dict)]
    preferred = config.DOWNLOAD_ASSET.strip().lower()
    chosen = None
    if preferred:
        for asset in assets:
            if str(asset.get("name", "")).lower() == preferred:
                chosen = asset
                break
    if chosen is None:
        for asset in assets:
            name = str(asset.get("name", "")).lower()
            if name.endswith((".exe", ".zip", ".rar", ".7z")):
                chosen = asset
                break
    if chosen is None and assets:
        chosen = assets[0]
    if chosen is not None and chosen.get("browser_download_url"):
        return str(chosen["browser_download_url"]), str(chosen.get("name") or "")
    return html_url, ""


def _fetch_sync(repo: str, token: str) -> dict:
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "faithbot/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8", "replace"))
    if not isinstance(payload, dict):
        raise ValueError("invalid release payload")
    url_out, file_name = _pick_asset(payload)
    if not url_out:
        raise ValueError("release has no url")
    return {
        "url": url_out,
        "file": file_name,
        "tag": str(payload.get("tag_name") or payload.get("name") or ""),
        "published_at": payload.get("published_at"),
        "html_url": payload.get("html_url") or url_out,
    }


async def latest_release() -> dict | None:
    """Latest release download info for GITHUB_REPO, cached briefly.

    Returns None when no release exists yet; falls back to DOWNLOAD_URL on
    API errors so the Download panel keeps working.
    """
    global _cache
    now = time.monotonic()
    stamp, cached = _cache
    if cached is not None and now - stamp < CACHE_TTL_SECONDS:
        return cached
    try:
        info = await asyncio.to_thread(_fetch_sync, config.GITHUB_REPO, config.GITHUB_TOKEN)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            fallback = {"url": config.DOWNLOAD_URL, "file": "", "tag": "latest", "published_at": None, "html_url": config.DOWNLOAD_URL}
            _cache = (now, fallback)
            return fallback
        log.warning("release lookup failed: HTTP %s", exc.code)
        if cached is not None:
            return cached
        return {"url": config.DOWNLOAD_URL, "file": "", "tag": "latest", "published_at": None, "html_url": config.DOWNLOAD_URL}
    except Exception:
        log.exception("release lookup failed")
        if cached is not None:
            return cached
        return {"url": config.DOWNLOAD_URL, "file": "", "tag": "latest", "published_at": None, "html_url": config.DOWNLOAD_URL}
    _cache = (now, info)
    return info
