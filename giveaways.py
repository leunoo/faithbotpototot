from __future__ import annotations

import asyncio
import logging
import random
import re
from datetime import UTC, datetime, timedelta

import discord

import eventlog
import runtime

log = logging.getLogger("faith.giveaways")

GIVEAWAY_COLOUR = 0xFEE75C
DURATION_RE = re.compile(r"^\s*(\d+)\s*([smhdw])\s*$", re.I)
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
MAX_WINNERS = 20
SCHEDULER_SECONDS = 15


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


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


def parse_duration(text: str) -> timedelta | None:
    match = DURATION_RE.match(text or "")
    if not match:
        return None
    amount = int(match.group(1))
    if amount <= 0:
        return None
    return timedelta(seconds=amount * _UNIT_SECONDS[match.group(2).lower()])


def _user_tag(user: discord.abc.User | None) -> str:
    if user is None:
        return "scheduler"
    return f"{user} ({getattr(user, 'id', '?')})"


def build_embed(record: dict) -> discord.Embed:
    ended = bool(record.get("ended"))
    cancelled = bool(record.get("cancelled"))
    ends = _parse_iso(record.get("ends_at"))
    entrants = record.get("entrants") or []
    winners = record.get("winner_ids") or []
    if cancelled:
        status = "Cancelled"
    elif ended:
        status = "Ended"
    else:
        status = "Open"
    embed = discord.Embed(
        title="GIVEAWAY",
        colour=GIVEAWAY_COLOUR if not cancelled else 0x95A5A6,
        description=f"## {record.get('prize', '')}\n\nClick **Enter** below to join.",
    )
    embed.add_field(name="Winners", value=str(record.get("winners", 1)), inline=True)
    embed.add_field(
        name="Ends",
        value=f"<t:{int(ends.timestamp())}:R>" if ends is not None else "—",
        inline=True,
    )
    embed.add_field(name="Entries", value=str(len(entrants)), inline=True)
    embed.add_field(name="Hosted by", value=f"<@{record.get('host_id')}>", inline=True)
    embed.add_field(name="Status", value=status, inline=True)
    if ended and not cancelled:
        if winners:
            embed.add_field(
                name="Won by",
                value=", ".join(f"<@{wid}>" for wid in winners),
                inline=False,
            )
        else:
            embed.add_field(name="Won by", value="No entries", inline=False)
    if record.get("rerolls"):
        embed.set_footer(text=f"Faith · giveaway {record.get('message_id')} · rerolled {record['rerolls']}x")
    else:
        embed.set_footer(text=f"Faith · giveaway {record.get('message_id')}")
    return embed


async def _refresh_message(record: dict, *, closed: bool = False) -> None:
    try:
        bot = runtime.bot()
        channel = bot.get_channel(int(record["channel_id"]))
        if channel is None:
            channel = await bot.fetch_channel(int(record["channel_id"]))
        message = await channel.fetch_message(int(record["message_id"]))
        await message.edit(embed=build_embed(record), view=GiveawayEnterView(disabled=closed))
    except Exception:
        log.exception("giveaway message refresh failed (%s)", record.get("message_id"))


async def _announce(record: dict, *, reroll: bool = False) -> None:
    try:
        bot = runtime.bot()
        channel = bot.get_channel(int(record["channel_id"]))
        if channel is None:
            channel = await bot.fetch_channel(int(record["channel_id"]))
        winners = record.get("winner_ids") or []
        if winners:
            mentions = " ".join(f"<@{wid}>" for wid in winners)
            content = f"🎉 Congratulations {mentions}! You won **{record.get('prize', '')}**"
            if reroll:
                content = f"🎉 Reroll! Congratulations {mentions}! You won **{record.get('prize', '')}**"
            await channel.send(content=content, allowed_mentions=discord.AllowedMentions(users=True))
        else:
            await channel.send(
                content=f"No valid entries. No winner was drawn for **{record.get('prize', '')}**.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
    except Exception:
        log.exception("giveaway announce failed (%s)", record.get("message_id"))


class GiveawayEnterView(discord.ui.View):
    def __init__(self, disabled: bool = False) -> None:
        super().__init__(timeout=None)
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = disabled

    @discord.ui.button(
        label="Enter",
        emoji="🎉",
        style=discord.ButtonStyle.success,
        custom_id="faith:giveaway:enter",
    )
    async def enter_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await enter_giveaway(interaction)


async def enter_giveaway(interaction: discord.Interaction) -> None:
    if interaction.message is None:
        await interaction.response.send_message("Giveaway message not found.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    gid = str(interaction.message.id)
    uid = str(interaction.user.id)
    now = datetime.now(UTC)

    def mutate(data: dict):
        giveaways = data.setdefault("giveaways", {})
        record = giveaways.get(gid)
        if record is None:
            return ("missing", None), False
        if record.get("ended") or record.get("cancelled"):
            return ("ended", dict(record)), False
        ends = _parse_iso(record.get("ends_at"))
        if ends is not None and now >= ends:
            return ("ended", dict(record)), False
        entrants = record.setdefault("entrants", [])
        if uid in [str(e) for e in entrants]:
            return ("already", dict(record)), False
        entrants.append(uid)
        return ("ok", dict(record)), True

    try:
        outcome, record = await runtime.store().update(mutate)
    except Exception:
        log.exception("giveaway enter failed")
        eventlog.fire(
            "error",
            "Giveaway Entry Error",
            fields=[
                ("User", _user_tag(interaction.user), True),
                ("Giveaway", gid, True),
            ],
        )
        await interaction.followup.send("Could not enter right now. Try again shortly.", ephemeral=True)
        return

    if outcome == "missing" or record is None:
        await interaction.followup.send("This giveaway no longer exists.", ephemeral=True)
        return
    if outcome == "ended":
        await interaction.followup.send("This giveaway has ended.", ephemeral=True)
        return
    count = len(record.get("entrants") or [])
    if outcome == "already":
        await interaction.followup.send(f"You're already entered. ({count} entries)", ephemeral=True)
        return

    await _refresh_message(record)
    eventlog.fire(
        "giveaway",
        "Giveaway Entry",
        fields=[
            ("User", _user_tag(interaction.user), True),
            ("Prize", str(record.get("prize", "—")), True),
            ("Entries", str(count), True),
            ("Giveaway", gid, True),
        ],
    )
    await interaction.followup.send(f"You're entered! ({count} entries)", ephemeral=True)


async def create_giveaway(
    channel: discord.TextChannel,
    prize: str,
    duration: timedelta,
    winners: int,
    host: discord.abc.User,
) -> dict:
    now = datetime.now(UTC)
    record = {
        "message_id": "pending",
        "channel_id": str(channel.id),
        "guild_id": str(channel.guild.id),
        "prize": prize.strip()[:200],
        "winners": max(1, min(int(winners), MAX_WINNERS)),
        "host_id": str(host.id),
        "created_at": _iso(now),
        "ends_at": _iso(now + duration),
        "ended": False,
        "cancelled": False,
        "entrants": [],
        "winner_ids": [],
        "rerolls": 0,
    }
    message = await channel.send(embed=build_embed(record), view=GiveawayEnterView())
    gid = str(message.id)
    record["message_id"] = gid

    def mutate(data: dict):
        data.setdefault("giveaways", {})[gid] = dict(record)
        return dict(record), True

    await runtime.store().update(mutate)
    eventlog.fire(
        "giveaway",
        "Giveaway Started",
        description=f"**{record['prize']}**",
        fields=[
            ("Channel", channel.mention, True),
            ("Winners", str(record["winners"]), True),
            ("Ends", f"<t:{int((now + duration).timestamp())}:R>", True),
            ("Hosted by", _user_tag(host), True),
            ("Message", message.jump_url, False),
        ],
    )
    return record


async def finish_giveaway(
    gid: str,
    *,
    reroll: bool = False,
    actor: discord.abc.User | None = None,
) -> dict:
    """End (or reroll) a giveaway. Returns {"status": ok|missing|already|error, "record": ...}."""
    now = datetime.now(UTC)

    def mutate(data: dict):
        giveaways = data.get("giveaways") or {}
        record = giveaways.get(gid)
        if record is None:
            return ("missing", None), False
        if record.get("cancelled"):
            return ("cancelled", dict(record)), False
        if record.get("ended") and not reroll:
            return ("already", dict(record)), False
        if reroll and not record.get("ended"):
            return ("open", dict(record)), False
        entrants = [str(e) for e in (record.get("entrants") or [])]
        if entrants:
            count = max(1, min(int(record.get("winners") or 1), len(entrants)))
            winners = random.sample(entrants, count)
        else:
            winners = []
        if reroll:
            record["winner_ids"] = winners
            record["rerolls"] = int(record.get("rerolls") or 0) + 1
            record["rerolled_at"] = _iso(now)
        else:
            record["ended"] = True
            record["ended_at"] = _iso(now)
            record["winner_ids"] = winners
        return ("ok", dict(record)), True

    try:
        outcome, record = await runtime.store().update(mutate)
    except Exception:
        log.exception("giveaway draw failed")
        eventlog.fire(
            "error",
            "Giveaway Draw Error",
            fields=[("Giveaway", gid, True), ("Reroll", str(reroll), True)],
        )
        return {"status": "error", "record": None}

    if outcome != "ok" or record is None:
        return {"status": outcome, "record": record}

    await _refresh_message(record, closed=True)
    await _announce(record, reroll=reroll)
    winner_ids = record.get("winner_ids") or []
    eventlog.fire(
        "giveaway",
        "Giveaway Rerolled" if reroll else "Giveaway Ended",
        fields=[
            ("Prize", str(record.get("prize", "—")), True),
            (
                "Winners",
                ", ".join(f"<@{wid}>" for wid in winner_ids) if winner_ids else "No entries",
                False,
            ),
            ("Entries", str(len(record.get("entrants") or [])), True),
            ("Hosted by", f"<@{record.get('host_id')}>", True),
            ("Channel", f"<#{record.get('channel_id')}>", True),
            ("By", _user_tag(actor), True),
        ],
    )
    return {"status": "ok", "record": record}


async def cancel_giveaway(gid: str, actor: discord.abc.User) -> dict:
    now = datetime.now(UTC)

    def mutate(data: dict):
        giveaways = data.get("giveaways") or {}
        record = giveaways.get(gid)
        if record is None:
            return ("missing", None), False
        if record.get("ended") or record.get("cancelled"):
            return ("already", dict(record)), False
        record["cancelled"] = True
        record["ended"] = True
        record["ended_at"] = _iso(now)
        record["cancelled_by"] = str(actor.id)
        return ("ok", dict(record)), True

    try:
        outcome, record = await runtime.store().update(mutate)
    except Exception:
        log.exception("giveaway cancel failed")
        eventlog.fire(
            "error",
            "Giveaway Cancel Error",
            fields=[("Giveaway", gid, True)],
        )
        return {"status": "error", "record": None}

    if outcome != "ok" or record is None:
        return {"status": outcome, "record": record}

    await _refresh_message(record, closed=True)
    eventlog.fire(
        "giveaway",
        "Giveaway Cancelled",
        fields=[
            ("Prize", str(record.get("prize", "—")), True),
            ("Entries", str(len(record.get("entrants") or [])), True),
            ("Channel", f"<#{record.get('channel_id')}>", True),
            ("By", _user_tag(actor), True),
        ],
    )
    return {"status": "ok", "record": record}


async def tick() -> None:
    now = datetime.now(UTC)
    try:
        data = await runtime.store().refresh()
    except Exception:
        log.exception("giveaway refresh failed")
        return
    due: list[str] = []
    for gid, record in (data.get("giveaways") or {}).items():
        if not isinstance(record, dict):
            continue
        if record.get("ended") or record.get("cancelled"):
            continue
        ends = _parse_iso(record.get("ends_at"))
        if ends is not None and now >= ends:
            due.append(gid)
    for gid in due:
        await finish_giveaway(gid)


async def run_scheduler(bot: discord.Client) -> None:
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            await tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("giveaway scheduler tick failed")
        await asyncio.sleep(SCHEDULER_SECONDS)
