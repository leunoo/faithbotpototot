from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _str(name: str, default: str = "") -> str:
    value = os.getenv(name, "").strip()
    return value if value else default


def _int(name: str, default: int | None = None) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number.") from exc


TOKEN = _str("DISCORD_TOKEN")
OWNER_ID = _int("OWNER_ID")
GUILD_ID = _int("GUILD_ID")

GITHUB_TOKEN = _str("GITHUB_TOKEN") or _str("GH_TOKEN")
GITHUB_REPO = _str("GITHUB_REPO", "leunoo/faithbotpototot")
GITHUB_BRANCH = _str("GITHUB_BRANCH", "main")
DATA_PATH = _str("DATA_PATH", "data/keys.json")

# Download link comes from the latest GitHub Release asset on GITHUB_REPO.
# DOWNLOAD_ASSET picks the asset name; DOWNLOAD_URL is the fallback if no release.
DOWNLOAD_ASSET = _str("DOWNLOAD_ASSET", "FaithLoader.exe")
DOWNLOAD_URL = _str(
    "DOWNLOAD_URL",
    "https://github.com/leunoo/faithbotpototot/releases/latest",
)

# Supabase Storage serves the loader file instead of GitHub Releases when set.
# Public bucket link: <SUPABASE_URL>/storage/v1/object/public/<SUPABASE_BUCKET>/<SUPABASE_FILE>
# Optional SUPABASE_SERVICE_KEY lets the bot hand out signed links for a private bucket.
def _supabase_base(raw: str) -> str:
    """Accept a bare project origin or a pasted REST/Storage endpoint URL."""
    value = raw.strip().rstrip("/")
    for suffix in ("/rest/v1", "/storage/v1/object", "/storage/v1"):
        if value.lower().endswith(suffix):
            value = value[: -len(suffix)].rstrip("/")
    return value


SUPABASE_URL = _supabase_base(_str("SUPABASE_URL"))
SUPABASE_BUCKET = _str("SUPABASE_BUCKET", "faith")
SUPABASE_FILE = _str("SUPABASE_FILE", "FaithLoader.exe")
SUPABASE_SERVICE_KEY = _str("SUPABASE_SERVICE_KEY") or _str("SUPABASE_KEY")

PORT = _int("PORT")
HWID_PEPPER = _str("HWID_PEPPER", "faith-hwid-pepper-v1")
RESET_LIMIT_PER_WEEK = _int("RESET_LIMIT_PER_WEEK", 15) or 15
RESET_WINDOW_DAYS = 7
REDEEM_ROLE_ID = _int("REDEEM_ROLE_ID", 1573814121516765317) or 1573814121516765317

# Support tickets (/panel ticket): optional category, staff role and transcript log.
# When TICKET_CATEGORY_ID is empty the ticket is created under the panel's category.
TICKET_CATEGORY_ID = _int("TICKET_CATEGORY_ID")
TICKET_STAFF_ROLE_ID = _int("TICKET_STAFF_ROLE_ID")
TICKET_LOG_CHANNEL_ID = _int("TICKET_LOG_CHANNEL_ID")

# Audit log channel. Hardcoded default; logins, failed attempts, keys, resets,
# tickets, welcomes and goodbyes are all posted here.
LOG_CHANNEL_ID = _int("LOG_CHANNEL_ID", 1586497601417781288) or 1586497601417781288

LIFETIME_PLANS = {"lifetime": None}
PLAN_DAYS = {"1d": 1, "3d": 3, "7d": 7, "30d": 30, "lifetime": None}
DURATION_CHOICES = ("1d", "3d", "7d", "30d", "lifetime", "custom")
MAX_CUSTOM_DAYS = 3650

HWID_MIN_LENGTH = 8
HWID_MAX_LENGTH = 128
AUTH_MAX_PER_WINDOW = 30
AUTH_WINDOW_SECONDS = 60
MAX_REQUEST_BYTES = 16 * 1024
