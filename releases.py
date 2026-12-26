from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

import config

log = logging.getLogger("faith.releases")

CACHE_TTL_SECONDS = 60
_cache: tuple[float, dict | None] = (0.0, None)
_supabase_cache: tuple[float, dict | None] = (0.0, None)


def _fallback() -> dict:
    return {
        "url": config.DOWNLOAD_URL,
        "file": "",
        "tag": "latest",
        "published_at": None,
        "html_url": config.DOWNLOAD_URL,
    }


# --- Supabase Storage -----------------------------------------------------


def supabase_public_url() -> str:
    base = config.SUPABASE_URL.rstrip("/")
    bucket = urllib.parse.quote(config.SUPABASE_BUCKET.strip("/"), safe="")
    path = urllib.parse.quote(config.SUPABASE_FILE.lstrip("/"), safe="/")
    return f"{base}/storage/v1/object/public/{bucket}/{path}"


def _head_sync(url: str) -> int:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "faithbot/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def _sign_sync() -> tuple[str, str]:
    """Create a short-lived signed URL for a private Supabase bucket. Returns (url, file)."""
    base = config.SUPABASE_URL.rstrip("/")
    bucket = urllib.parse.quote(config.SUPABASE_BUCKET.strip("/"), safe="")
    path = urllib.parse.quote(config.SUPABASE_FILE.lstrip("/"), safe="/")
    url = f"{base}/storage/v1/object/sign/{bucket}/{path}"
    body = json.dumps({"expiresIn": 3600}).encode("utf-8")
    headers = {
        "apikey": config.SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {config.SUPABASE_SERVICE_KEY}",
        "Content-Type": "application/json",
        "User-Agent": "faithbot/1.0",
    }
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8", "replace"))
    signed = str(payload.get("signedURL") or payload.get("signedUrl") or "")
    if not signed:
        raise ValueError("supabase sign returned no url")
    if signed.startswith("/"):
        signed = base + "/storage/v1" + signed
    return signed, config.SUPABASE_FILE


def _supabase_fetch_sync() -> dict:
    public = supabase_public_url()
    status = _head_sync(public)
    if status == 200:
        return {
            "url": public,
            "file": config.SUPABASE_FILE,
            "tag": "supabase",
            "published_at": None,
            "html_url": public,
        }
    if config.SUPABASE_SERVICE_KEY:
        signed, name = _sign_sync()
        return {
            "url": signed,
            "file": name,
            "tag": "supabase",
            "published_at": None,
            "html_url": public,
        }
    raise LookupError(f"supabase object not public (HEAD {status})")


async def _supabase_info() -> dict | None:
    global _supabase_cache
    now = time.monotonic()
    stamp, cached = _supabase_cache
    if cached is not None and now - stamp < CACHE_TTL_SECONDS:
        return cached
    try:
        info = await asyncio.to_thread(_supabase_fetch_sync)
    except Exception as exc:
        log.warning("supabase download lookup failed: %s", exc)
        return None
    _supabase_cache = (now, info)
    return info


# --- GitHub Releases (fallback) ------------------------------------------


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


async def latest_release() -> dict:
    """Latest GitHub release download info for GITHUB_REPO, cached briefly."""
    global _cache
    now = time.monotonic()
    stamp, cached = _cache
    if cached is not None and now - stamp < CACHE_TTL_SECONDS:
        return cached
    try:
        info = await asyncio.to_thread(_fetch_sync, config.GITHUB_REPO, config.GITHUB_TOKEN)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            fallback = _fallback()
            _cache = (now, fallback)
            return fallback
        log.warning("release lookup failed: HTTP %s", exc.code)
        if cached is not None:
            return cached
        return _fallback()
    except Exception:
        log.exception("release lookup failed")
        if cached is not None:
            return cached
        return _fallback()
    _cache = (now, info)
    return info


async def latest_download() -> dict:
    """Where the Download panel should send users.

    Prefers Supabase Storage when SUPABASE_URL is set; falls back to the latest
    GitHub Release, then DOWNLOAD_URL.
    """
    if config.SUPABASE_URL:
        info = await _supabase_info()
        if info is not None:
            return info
    return await latest_release()
