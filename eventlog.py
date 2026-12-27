from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

import discord

import config
import runtime

log = logging.getLogger("faith.events")

BRAND = 0xE8A0B4
OK = 0x57F287
FAIL = 0xED4245
WARN = 0xFEE75C
INFO = 0x5865F2

KIND_COLOUR = {
    "key": BRAND,
    "panel": BRAND,
    "login": OK,
    "login_fail": FAIL,
    "crack": FAIL,
    "check": INFO,
    "reset": BRAND,
    "reset_fail": FAIL,
    "redeem": BRAND,
    "redeem_fail": FAIL,
    "download": INFO,
    "download_fail": FAIL,
    "ticket_open": INFO,
    "ticket_open_fail": FAIL,
    "ticket_denied": FAIL,
    "ticket_close": BRAND,
    "giveaway": WARN,
    "giveaway_fail": FAIL,
    "command": INFO,
    "api": WARN,
    "error": FAIL,
    "welcome": OK,
    "goodbye": WARN,
    "system": INFO,
}


async def _emit(
    kind: str,
    title: str,
    description: str = "",
    fields: list[tuple[str, str, bool]] | None = None,
    colour: int | None = None,
) -> None:
    try:
        bot = runtime.bot()
    except Exception:
        return
    embed = discord.Embed(
        title=title,
        description=(description or "")[:3900] or None,
        colour=colour if colour is not None else KIND_COLOUR.get(kind, BRAND),
        timestamp=datetime.now(UTC),
    )
    for name, value, inline in (fields or [])[:25]:
        text = str(value) if value not in (None, "") else "—"
        embed.add_field(name=str(name)[:256], value=text[:1024], inline=bool(inline))
    embed.set_footer(text=f"Faith · {kind}")
    try:
        channel = bot.get_channel(config.LOG_CHANNEL_ID)
        if channel is None:
            channel = await bot.fetch_channel(config.LOG_CHANNEL_ID)
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    except Exception:
        log.exception("event log send failed (%s)", title)


def fire(
    kind: str,
    title: str,
    description: str = "",
    fields: list[tuple[str, str, bool]] | None = None,
    colour: int | None = None,
) -> None:
    """Schedule a log embed from any thread or loop. Never raises."""
    try:
        coro = _emit(kind, title, description, fields, colour)
        target = runtime.loop()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if target is not None and not target.is_closed():
            if running is target:
                target.create_task(coro)
            else:
                asyncio.run_coroutine_threadsafe(coro, target)
        elif running is not None:
            running.create_task(coro)
        else:
            coro.close()
    except Exception:
        log.exception("event log schedule failed (%s)", title)
