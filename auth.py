from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import UTC, datetime, timedelta

import config

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
KEY_RE = re.compile(r"^FAITH(?:-[A-Z0-9]{5}){4}$")
HWID_ALLOWED = set("abcdefghijklmnopqrstuvwxyz0123456789-_.:")


def now_utc() -> datetime:
    return datetime.now(UTC)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


# --- keys -----------------------------------------------------------------


def generate_key() -> str:
    groups = ["".join(secrets.choice(ALPHABET) for _ in range(5)) for _ in range(4)]
    return "FAITH-" + "-".join(groups)


def normalize_key(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    value = "-".join(raw.strip().upper().split())
    value = value.replace(" ", "")
    if value and not value.startswith("FAITH-"):
        compact = re.sub(r"[^A-Z0-9]", "", value)
        if len(compact) == 23 and compact.startswith("FAITH"):
            value = "FAITH-" + "-".join(compact[5:][i : i + 5] for i in range(0, 20, 5))
    return value


def valid_key_format(key: str) -> bool:
    return bool(KEY_RE.match(key))


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def key_prefix(key: str) -> str:
    return key[:14] + "..." if len(key) > 14 else key


# --- hwid -----------------------------------------------------------------


def normalize_hwid(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    value = "".join(raw.strip().split()).lower()
    if not (config.HWID_MIN_LENGTH <= len(value) <= config.HWID_MAX_LENGTH):
        return None
    if any(ch not in HWID_ALLOWED for ch in value):
        return None
    return value


def hash_hwid(normalized: str) -> str:
    payload = f"{config.HWID_PEPPER}:{normalized}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def fingerprint_hwid(digest: str) -> str:
    upper = digest.upper()
    return f"{upper[:4]}-{upper[4:8]}"


# --- records --------------------------------------------------------------


def plan_days(plan: str, custom_days: int = 0) -> int | None:
    if plan == "lifetime":
        return None
    if plan == "custom":
        if not (1 <= custom_days <= config.MAX_CUSTOM_DAYS):
            raise ValueError(f"custom duration must be 1..{config.MAX_CUSTOM_DAYS} days")
        return custom_days
    if plan in config.PLAN_DAYS:
        return config.PLAN_DAYS[plan]
    raise ValueError("unknown duration")


def create_record(
    plan: str,
    custom_days: int = 0,
    discord_id: int | None = None,
    note: str = "",
    now: datetime | None = None,
) -> dict:
    now = now or now_utc()
    days = plan_days(plan, custom_days)
    expires = None if days is None else now + timedelta(days=days)
    return {
        "plan": plan,
        "days": days,
        "created_at": iso(now),
        "expires_at": iso(expires) if expires else None,
        "lifetime": days is None,
        "status": "active",
        "discord_id": str(discord_id) if discord_id else None,
        "note": note[:120],
        "hwid_hash": None,
        "hwid_bound_at": None,
        "resets": [],
        "last_auth": None,
        "auth_count": 0,
    }


def is_expired(record: dict, now: datetime | None = None) -> bool:
    if record.get("lifetime"):
        return False
    expires = parse_iso(record.get("expires_at"))
    if expires is None:
        return False
    return (now or now_utc()) >= expires


def resets_used(record: dict, now: datetime | None = None) -> int:
    now = now or now_utc()
    cutoff = now - timedelta(days=config.RESET_WINDOW_DAYS)
    count = 0
    for stamp in record.get("resets") or []:
        parsed = parse_iso(stamp)
        if parsed is not None and parsed > cutoff:
            count += 1
    return count


def resets_left(record: dict, now: datetime | None = None) -> int:
    return max(0, config.RESET_LIMIT_PER_WEEK - resets_used(record, now))


def find_by_key(data: dict, key: str) -> tuple[str | None, dict | None]:
    digest = hash_key(key)
    record = data["keys"].get(digest)
    return (digest, record) if record is not None else (None, None)


def find_by_discord(data: dict, discord_id: int) -> tuple[str | None, dict | None]:
    target = str(discord_id)
    now = now_utc()
    best: tuple[str, dict] | tuple[None, None] = (None, None)
    for digest, record in data["keys"].items():
        if str(record.get("discord_id")) != target:
            continue
        if record.get("status") != "active" or is_expired(record, now):
            continue
        if best[1] is None:
            best = (digest, record)
    return best


def public_view(digest: str, record: dict, now: datetime | None = None) -> dict:
    now = now or now_utc()
    expired = is_expired(record, now)
    state = record.get("status", "active")
    if state == "active" and expired:
        state = "expired"
    return {
        "id": digest[:12],
        "plan": record.get("plan"),
        "days": record.get("days"),
        "lifetime": bool(record.get("lifetime")),
        "status": state,
        "created_at": record.get("created_at"),
        "expires_at": record.get("expires_at"),
        "discord_id": record.get("discord_id"),
        "note": record.get("note", ""),
        "hwid_bound": bool(record.get("hwid_hash")),
        "hwid_fingerprint": fingerprint_hwid(record["hwid_hash"]) if record.get("hwid_hash") else None,
        "hwid_bound_at": record.get("hwid_bound_at"),
        "resets_used": resets_used(record, now),
        "resets_left": resets_left(record, now),
        "last_auth": record.get("last_auth"),
        "auth_count": int(record.get("auth_count") or 0),
    }


# --- client auth ----------------------------------------------------------


def authorize(
    data: dict,
    raw_key: object,
    raw_hwid: object,
    now: datetime | None = None,
) -> tuple[int, dict, bool]:
    """Validate key + hwid. Returns (http_status, body, changed)."""
    now = now or now_utc()
    key = normalize_key(raw_key)
    hwid = normalize_hwid(raw_hwid)
    if not key or not valid_key_format(key):
        return 401, {"ok": False, "valid": False, "code": "invalid_key", "message": "Invalid key."}, False
    if hwid is None:
        return 400, {"ok": False, "valid": False, "code": "bad_hwid", "message": "Invalid device id."}, False

    digest, record = find_by_key(data, key)
    if record is None:
        return 401, {"ok": False, "valid": False, "code": "invalid_key", "message": "Invalid key."}, False
    if record.get("status") != "active":
        return 403, {"ok": False, "valid": False, "code": "revoked", "message": "This key has been revoked."}, False
    if is_expired(record, now):
        return 403, {"ok": False, "valid": False, "code": "expired", "message": "This key has expired."}, False

    device = hash_hwid(hwid)
    bound = record.get("hwid_hash")
    changed = False
    if not bound:
        record["hwid_hash"] = device
        record["hwid_bound_at"] = iso(now)
        changed = True
        note = "Device bound to key."
    elif hmac.compare_digest(bound, device):
        note = "Key active."
    else:
        return (
            409,
            {
                "ok": False,
                "valid": False,
                "code": "hwid_mismatch",
                "message": "Key is bound to another device. Reset HWID in Discord.",
                "resets_left": resets_left(record, now),
            },
            False,
        )

    record["last_auth"] = iso(now)
    record["auth_count"] = int(record.get("auth_count") or 0) + 1
    changed = True
    body = {
        "ok": True,
        "valid": True,
        "message": note,
        "plan": record.get("plan"),
        "days": record.get("days"),
        "lifetime": bool(record.get("lifetime")),
        "expires_at": record.get("expires_at"),
        "hwid_bound": True,
        "resets_left": resets_left(record, now),
        "server_time": iso(now),
    }
    return 200, body, changed


def check_key(data: dict, raw_key: object, now: datetime | None = None) -> tuple[int, dict]:
    now = now or now_utc()
    key = normalize_key(raw_key)
    if not key or not valid_key_format(key):
        return 401, {"ok": False, "valid": False, "code": "invalid_key", "message": "Invalid key."}
    _, record = find_by_key(data, key)
    if record is None:
        return 401, {"ok": False, "valid": False, "code": "invalid_key", "message": "Invalid key."}
    if record.get("status") != "active":
        return 403, {"ok": False, "valid": False, "code": "revoked", "message": "This key has been revoked."}
    if is_expired(record, now):
        return 403, {"ok": False, "valid": False, "code": "expired", "message": "This key has expired."}
    return 200, {
        "ok": True,
        "valid": True,
        "plan": record.get("plan"),
        "days": record.get("days"),
        "lifetime": bool(record.get("lifetime")),
        "expires_at": record.get("expires_at"),
        "hwid_bound": bool(record.get("hwid_hash")),
        "resets_left": resets_left(record, now),
    }


# --- hwid reset -----------------------------------------------------------


def reset_hwid(
    data: dict,
    caller_id: int,
    is_owner: bool,
    ident: str = "",
    now: datetime | None = None,
) -> tuple[int, str, dict | None]:
    """Clear the bound device for a key (by key string, or by caller's account)."""
    now = now or now_utc()
    ident = (ident or "").strip()
    digest = None
    record = None
    if ident:
        key = normalize_key(ident)
        if valid_key_format(key):
            digest, record = find_by_key(data, key)
        if record is None and ident.isdigit():
            digest, record = find_by_discord(data, int(ident))
        if record is None:
            return 404, "No license found for that key or account.", None
        owner_id = record.get("discord_id")
        if owner_id and str(owner_id) != str(caller_id) and not is_owner:
            return 403, "That key belongs to another Discord account.", None
    else:
        digest, record = find_by_discord(data, caller_id)
        if record is None:
            return 404, "No active license is linked to your Discord account. Enter your key.", None

    if record.get("status") != "active":
        return 403, "This key has been revoked.", None
    if is_expired(record, now):
        return 403, "This key has expired.", None
    if not record.get("hwid_hash"):
        return 200, "No device is bound to this key right now - nothing to reset.", record
    if not is_owner:
        if resets_used(record, now) >= config.RESET_LIMIT_PER_WEEK:
            return 429, (
                f"Reset limit reached ({config.RESET_LIMIT_PER_WEEK} per week). "
                "Try again later or contact the owner."
            ), None
        record.setdefault("resets", []).append(iso(now))
    record["hwid_hash"] = None
    record["hwid_bound_at"] = None
    return 200, "HWID reset. The next login from any device will bind to this key.", record


# --- redeem ---------------------------------------------------------------


def redeem_key(
    data: dict,
    caller_id: int,
    raw_key: object,
    now: datetime | None = None,
) -> tuple[int, str, dict | None, bool]:
    """Link a license key to the caller's Discord account. Returns (code, message, record, changed)."""
    now = now or now_utc()
    key = normalize_key(raw_key)
    if not key or not valid_key_format(key):
        return 400, "That doesn't look like a Faith key. Format: FAITH-XXXXX-XXXXX-XXXXX-XXXXX", None, False
    _, record = find_by_key(data, key)
    if record is None:
        return 404, "Key not found.", None, False
    if record.get("status") != "active":
        return 403, "This key has been revoked.", None, False
    if is_expired(record, now):
        return 403, "This key has expired.", None, False
    owner_id = record.get("discord_id")
    if owner_id and str(owner_id) == str(caller_id):
        return 200, "This key is already linked to your Discord account.", record, False
    if owner_id:
        return 403, "This key is already linked to another Discord account.", None, False
    record["discord_id"] = str(caller_id)
    record["redeemed_at"] = iso(now)
    return 200, "Key redeemed and linked to your Discord account.", record, True
