from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

import discord
from discord import app_commands
from discord.ext import commands

import auth
import config
import eventlog
import giveaways
import http_api
import panels
import runtime
from store import GitHubStore

log = logging.getLogger("faith")

DURATION_CHOICES = [
    app_commands.Choice(name=name, value=name) for name in config.DURATION_CHOICES
]


async def owner_only(interaction: discord.Interaction) -> bool:
    if interaction.user.id != runtime.owner_id():
        await interaction.response.send_message(
            "Only the bot owner can manage keys.", ephemeral=True
        )
        return False
    return True


def _format_expiry(record: dict) -> str:
    if record.get("lifetime"):
        return "Lifetime"
    raw = record.get("expires_at")
    parsed = auth.parse_iso(raw)
    if parsed is None:
        return "—"
    return parsed.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _record_embed(title: str, record: dict, key: str | None = None) -> discord.Embed:
    view = auth.public_view("cmd", record)
    embed = discord.Embed(title=title, colour=panels.BRAND)
    if key:
        embed.description = f"```\n{key}\n```"
    embed.add_field(name="Plan", value=str(view["plan"]), inline=True)
    embed.add_field(name="Expires", value=_format_expiry(record), inline=True)
    embed.add_field(name="Status", value=view["status"], inline=True)
    embed.add_field(name="Account", value=f"<@{view['discord_id']}>" if view["discord_id"] else "unlinked", inline=True)
    embed.add_field(name="Device", value=view["hwid_fingerprint"] or "not bound", inline=True)
    embed.add_field(name="Resets left", value=str(view["resets_left"]), inline=True)
    if view["note"]:
        embed.add_field(name="Note", value=view["note"], inline=False)
    embed.set_footer(text="Faith · License Service")
    return embed


async def _sync_commands(bot: commands.Bot) -> None:
    try:
        if config.GUILD_ID is not None:
            guild = discord.Object(id=config.GUILD_ID)
            bot.tree.copy_global_to(guild=guild)
            synced = await bot.tree.sync(guild=guild)
        else:
            synced = await bot.tree.sync()
        log.info("Synced %s application commands.", len(synced))
    except discord.HTTPException:
        log.exception("Application command sync failed.")


class FaithBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.members = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
            allowed_mentions=discord.AllowedMentions(everyone=False, users=True, roles=False),
        )
        self.http_server: http_api.ApiServer | None = None
        self.giveaway_task: asyncio.Task | None = None
        self._online_logged = False

    async def setup_hook(self) -> None:
        app_info = await self.application_info()
        if config.OWNER_ID:
            owner_id = config.OWNER_ID
        elif app_info.team and app_info.team.owner_id:
            owner_id = app_info.team.owner_id
        else:
            owner_id = app_info.owner.id if app_info.owner else 0

        store = GitHubStore(
            repo=config.GITHUB_REPO,
            branch=config.GITHUB_BRANCH,
            path=config.DATA_PATH,
            token=config.GITHUB_TOKEN,
            local_fallback=config.BASE_DIR / "local_data" / "keys.json",
        )
        runtime.bind(self, store, owner_id)
        runtime.bind_loop(asyncio.get_running_loop())
        log.info(
            "Owner gate: %s | storage: %s | repo: %s",
            owner_id,
            "github" if store.remote else "local-fallback",
            config.GITHUB_REPO,
        )
        log.info(
            "Download source: %s",
            (
                f"supabase {config.SUPABASE_URL}/storage/v1/object/public/"
                f"{config.SUPABASE_BUCKET}/{config.SUPABASE_FILE}"
                if config.SUPABASE_URL
                else "github-release fallback (SUPABASE_URL is empty)"
            ),
        )

        self.add_view(panels.ResetPanelView())
        self.add_view(panels.DownloadPanelView())
        self.add_view(panels.RedeemPanelView())
        self.add_view(panels.TicketPanelView())
        self.add_view(panels.TicketControlView())
        self.add_view(giveaways.GiveawayEnterView())
        self.tree.on_error = self.on_tree_error
        self.http_server = http_api.start_server()
        self.giveaway_task = asyncio.create_task(giveaways.run_scheduler(self))
        await _sync_commands(self)

    async def on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
        log.exception("application command error", exc_info=error)
        command = getattr(interaction.command, "qualified_name", "unknown")
        eventlog.fire(
            "error",
            "Command Error",
            fields=[
                ("Command", f"/{command}", True),
                ("User", f"{interaction.user} ({interaction.user.id})", True),
                ("Error", f"{type(error).__name__}: {error}", False),
            ],
        )
        try:
            if interaction.response.is_done():
                await interaction.followup.send("Something went wrong. Try again shortly.", ephemeral=True)
            else:
                await interaction.response.send_message("Something went wrong. Try again shortly.", ephemeral=True)
        except Exception:
            pass

    async def close(self) -> None:
        task = getattr(self, "giveaway_task", None)
        if task is not None:
            task.cancel()
        if self.http_server is not None:
            await asyncio.to_thread(http_api.stop_server, self.http_server)
            self.http_server = None
        await super().close()

    async def on_ready(self) -> None:
        log.info(
            "Logged in as %s (%s) in %s guild(s).",
            self.user,
            self.user.id if self.user else "?",
            len(self.guilds),
        )
        if not self._online_logged:
            self._online_logged = True
            eventlog.fire(
                "system",
                "Bot Online",
                fields=[
                    ("User", f"{self.user} ({self.user.id})" if self.user else "—", True),
                    ("Guilds", str(len(self.guilds)), True),
                    ("Log channel", f"<#{config.LOG_CHANNEL_ID}>", True),
                ],
            )

    async def on_member_join(self, member: discord.Member) -> None:
        created = member.created_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
        eventlog.fire(
            "welcome",
            "Member Joined",
            description=f"{member.mention} joined **{member.guild.name}**.",
            fields=[
                ("User", f"{member} ({member.id})", True),
                ("Account created", created, True),
                ("Members now", str(member.guild.member_count), True),
            ],
        )

    async def on_member_remove(self, member: discord.Member) -> None:
        joined = (
            member.joined_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
            if member.joined_at
            else "—"
        )
        roles = ", ".join(r.name for r in getattr(member, "roles", []) if r.name != "@everyone") or "—"
        eventlog.fire(
            "goodbye",
            "Member Left",
            description=f"{member.mention} left **{member.guild.name}**.",
            fields=[
                ("User", f"{member} ({member.id})", True),
                ("Joined", joined, True),
                ("Members now", str(member.guild.member_count), True),
                ("Roles", roles[:1024], False),
            ],
        )


bot = FaithBot()
key_group = app_commands.Group(name="key", description="Manage Faith license keys (owner only)")
panel_group = app_commands.Group(name="panel", description="Post Faith panels (owner only)")


@key_group.command(name="generate", description="Generate a new license key")
@app_commands.choices(duration=DURATION_CHOICES)
@app_commands.describe(
    duration="1d, 3d, 7d, 30d, lifetime, or custom",
    days="Duration in days when duration=custom (1-3650)",
    user="Optionally link the key to a Discord account",
    note="Optional label for this key",
)
async def key_generate(
    interaction: discord.Interaction,
    duration: app_commands.Choice[str],
    days: int = 0,
    user: discord.User | None = None,
    note: str = "",
) -> None:
    if not await owner_only(interaction):
        return
    plan = duration.value
    if plan == "custom":
        if not (1 <= days <= config.MAX_CUSTOM_DAYS):
            await interaction.response.send_message(
                f"custom needs days between 1 and {config.MAX_CUSTOM_DAYS}.", ephemeral=True
            )
            return
    elif days:
        days = 0

    await interaction.response.defer(ephemeral=True, thinking=True)

    def mutate(data: dict):
        key = auth.generate_key()
        digest = auth.hash_key(key)
        while digest in data["keys"]:
            key = auth.generate_key()
            digest = auth.hash_key(key)
        record = auth.create_record(plan, days, user.id if user else None, note)
        data["keys"][digest] = record
        return (key, record), True

    try:
        key, record = await runtime.store().update(mutate)
    except Exception as exc:
        log.exception("generate failed")
        detail = f"{type(exc).__name__}: {exc}".replace("`", "'")[:240]
        eventlog.fire(
            "error",
            "Key Generate Error",
            fields=[
                ("By", f"{interaction.user} ({interaction.user.id})", True),
                ("Plan", plan, True),
                ("Error", detail, False),
            ],
        )
        await interaction.followup.send(
            f"Could not save the new key. Try again.\n`{detail}`", ephemeral=True
        )
        return
    embed = _record_embed("License Key Created", record, key)
    await interaction.followup.send(embed=embed, ephemeral=True)
    view = auth.public_view(auth.hash_key(key), record)
    eventlog.fire(
        "key",
        "Key Created",
        fields=[
            ("Key", f"```\n{key}\n```", False),
            ("Key ID", f"`{view['id']}`", True),
            ("Plan", f"{plan}" + (f" ({days}d)" if plan == "custom" else ""), True),
            ("Expires", _format_expiry(record), True),
            ("Account", f"<@{user.id}>" if user else "unlinked", True),
            ("Note", note or "—", True),
            ("By", f"{interaction.user} ({interaction.user.id})", True),
        ],
    )


@key_group.command(name="revoke", description="Revoke a license key")
@app_commands.describe(key="The license key to revoke")
async def key_revoke(interaction: discord.Interaction, key: str) -> None:
    if not await owner_only(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    normalized = auth.normalize_key(key)

    def mutate(data: dict):
        digest, record = auth.find_by_key(data, normalized)
        if record is None:
            return None, False
        if record.get("status") == "revoked":
            return record, False
        record["status"] = "revoked"
        record["revoked_at"] = auth.iso(auth.now_utc())
        return record, True

    try:
        record = await runtime.store().update(mutate)
    except Exception as exc:
        log.exception("revoke failed")
        eventlog.fire(
            "error",
            "Key Revoke Error",
            fields=[
                ("By", f"{interaction.user} ({interaction.user.id})", True),
                ("Key", f"`{auth.key_prefix(normalized)}`", True),
                ("Error", f"{type(exc).__name__}: {exc}", False),
            ],
        )
        await interaction.followup.send("Could not revoke the key. Try again.", ephemeral=True)
        return
    if record is None:
        await interaction.followup.send("Key not found.", ephemeral=True)
        eventlog.fire(
            "command",
            "Key Revoke: Not Found",
            fields=[
                ("By", f"{interaction.user} ({interaction.user.id})", True),
                ("Key", f"`{auth.key_prefix(normalized)}`", True),
            ],
        )
        return
    await interaction.followup.send(embed=_record_embed("License Key Revoked", record), ephemeral=True)
    view = auth.public_view("cmd", record)
    eventlog.fire(
        "key",
        "Key Revoked",
        fields=[
            ("Key ID", f"`{view['id']}`", True),
            ("Plan", str(view["plan"]), True),
            ("Account", f"<@{view['discord_id']}>" if view["discord_id"] else "unlinked", True),
            ("By", f"{interaction.user} ({interaction.user.id})", True),
        ],
    )


@key_group.command(name="info", description="Show a license key's status")
@app_commands.describe(key="The license key to inspect")
async def key_info(interaction: discord.Interaction, key: str) -> None:
    if not await owner_only(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    data = await runtime.store().refresh()
    digest, record = auth.find_by_key(data, auth.normalize_key(key))
    if record is None:
        await interaction.followup.send("Key not found.", ephemeral=True)
        eventlog.fire(
            "command",
            "Key Info: Not Found",
            fields=[
                ("By", f"{interaction.user} ({interaction.user.id})", True),
                ("Key", f"`{auth.key_prefix(auth.normalize_key(key))}`", True),
            ],
        )
        return
    await interaction.followup.send(embed=_record_embed("License Key Info", record), ephemeral=True)
    view = auth.public_view(digest or "", record)
    eventlog.fire(
        "command",
        "Key Info",
        fields=[
            ("By", f"{interaction.user} ({interaction.user.id})", True),
            ("Key ID", f"`{view['id']}`", True),
            ("Plan", str(view["plan"]), True),
            ("Status", str(view["status"]), True),
            ("Expires", _format_expiry(record), True),
            ("Account", f"<@{view['discord_id']}>" if view["discord_id"] else "unlinked", True),
            ("Auth count", str(view["auth_count"]), True),
        ],
    )


@key_group.command(name="list", description="List license keys (optionally for one account)")
@app_commands.describe(user="Only show keys linked to this Discord account")
async def key_list(interaction: discord.Interaction, user: discord.User | None = None) -> None:
    if not await owner_only(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    data = await runtime.store().refresh()
    now = datetime.now(UTC)
    lines: list[str] = []
    for digest, record in data.get("keys", {}).items():
        if user is not None and str(record.get("discord_id")) != str(user.id):
            continue
        view = auth.public_view(digest, record, now)
        expiry = "lifetime" if view["lifetime"] else (view["expires_at"] or "—")[:10]
        who = f"<@{view['discord_id']}>" if view["discord_id"] else "unlinked"
        lines.append(
            f"`{view['id']}` · {view['plan']} · {view['status']} · exp {expiry} · {who} · dev {view['hwid_fingerprint'] or '—'}"
        )
    if not lines:
        await interaction.followup.send("No keys found.", ephemeral=True)
        eventlog.fire(
            "command",
            "Key List",
            fields=[
                ("By", f"{interaction.user} ({interaction.user.id})", True),
                ("Filter user", f"<@{user.id}>" if user else "none", True),
                ("Keys", "0", True),
            ],
        )
        return
    eventlog.fire(
        "command",
        "Key List",
        fields=[
            ("By", f"{interaction.user} ({interaction.user.id})", True),
            ("Filter user", f"<@{user.id}>" if user else "none", True),
            ("Keys", str(len(lines)), True),
        ],
    )
    shown = lines[:25]
    embed = discord.Embed(
        title="License Keys",
        colour=panels.BRAND,
        description="\n".join(shown) + (f"\n…and {len(lines) - len(shown)} more" if len(lines) > len(shown) else ""),
    )
    embed.set_footer(text=f"Faith · {len(lines)} key(s)")
    await interaction.followup.send(embed=embed, ephemeral=True)


@key_group.command(name="reset", description="Clear the bound device on a key (owner, unlimited)")
@app_commands.describe(key="The license key to unbind")
async def key_reset(interaction: discord.Interaction, key: str) -> None:
    if not await owner_only(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    normalized = auth.normalize_key(key)

    def mutate(data: dict):
        code, message, record = auth.reset_hwid(data, interaction.user.id, True, normalized)
        return (code, message, record), (code == 200 and record is not None)

    try:
        code, message, record = await runtime.store().update(mutate)
    except Exception as exc:
        log.exception("reset failed")
        eventlog.fire(
            "error",
            "Key Reset Error",
            fields=[
                ("By", f"{interaction.user} ({interaction.user.id})", True),
                ("Key", f"`{auth.key_prefix(normalized)}`", True),
                ("Error", f"{type(exc).__name__}: {exc}", False),
            ],
        )
        await interaction.followup.send("Could not reset the key. Try again.", ephemeral=True)
        return
    await interaction.followup.send(embed=panels.reset_result_embed(code, message, record), ephemeral=True)
    panels.log_reset_result(interaction.user, code, message, record, source="owner command")


@panel_group.command(name="reset", description="Post the HWID Reset panel in a channel")
@app_commands.describe(channel="Channel to post the panel in")
async def panel_reset(interaction: discord.Interaction, channel: discord.TextChannel) -> None:
    if not await owner_only(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        message = await channel.send(embed=panels.reset_panel_embed(), view=panels.ResetPanelView())
    except Exception as exc:
        log.exception("panel post failed")
        eventlog.fire(
            "error",
            "Panel Post Failed",
            fields=[
                ("Channel", channel.mention, True),
                ("By", f"{interaction.user} ({interaction.user.id})", True),
                ("Error", f"{type(exc).__name__}: {exc}", False),
            ],
        )
        await interaction.followup.send("Could not post in that channel.", ephemeral=True)
        return
    await interaction.followup.send(f"HWID Reset panel posted: {message.jump_url}", ephemeral=True)
    eventlog.fire(
        "panel",
        "Panel Posted",
        description=message.jump_url,
        fields=[
            ("Panel", "HWID Reset", True),
            ("Channel", channel.mention, True),
            ("By", f"{interaction.user} ({interaction.user.id})", True),
        ],
    )


@panel_group.command(name="redeem", description="Post the Redeem License panel in a channel")
@app_commands.describe(channel="Channel to post the panel in")
async def panel_redeem(interaction: discord.Interaction, channel: discord.TextChannel) -> None:
    if not await owner_only(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        message = await channel.send(embed=panels.redeem_panel_embed(), view=panels.RedeemPanelView())
    except Exception as exc:
        log.exception("panel post failed")
        eventlog.fire(
            "error",
            "Panel Post Failed",
            fields=[
                ("Channel", channel.mention, True),
                ("By", f"{interaction.user} ({interaction.user.id})", True),
                ("Error", f"{type(exc).__name__}: {exc}", False),
            ],
        )
        await interaction.followup.send("Could not post in that channel.", ephemeral=True)
        return
    await interaction.followup.send(f"Redeem panel posted: {message.jump_url}", ephemeral=True)
    eventlog.fire(
        "panel",
        "Panel Posted",
        description=message.jump_url,
        fields=[
            ("Panel", "Redeem License", True),
            ("Channel", channel.mention, True),
            ("By", f"{interaction.user} ({interaction.user.id})", True),
        ],
    )


@panel_group.command(name="download", description="Post the Download panel in a channel")
@app_commands.describe(channel="Channel to post the panel in")
async def panel_download(interaction: discord.Interaction, channel: discord.TextChannel) -> None:
    if not await owner_only(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        message = await channel.send(embed=panels.download_panel_embed(), view=panels.DownloadPanelView())
    except Exception as exc:
        log.exception("panel post failed")
        eventlog.fire(
            "error",
            "Panel Post Failed",
            fields=[
                ("Channel", channel.mention, True),
                ("By", f"{interaction.user} ({interaction.user.id})", True),
                ("Error", f"{type(exc).__name__}: {exc}", False),
            ],
        )
        await interaction.followup.send("Could not post in that channel.", ephemeral=True)
        return
    await interaction.followup.send(f"Download panel posted: {message.jump_url}", ephemeral=True)
    eventlog.fire(
        "panel",
        "Panel Posted",
        description=message.jump_url,
        fields=[
            ("Panel", "Download", True),
            ("Channel", channel.mention, True),
            ("By", f"{interaction.user} ({interaction.user.id})", True),
        ],
    )


@panel_group.command(name="ticket", description="Post the support ticket panel in a channel")
@app_commands.describe(channel="Channel to post the panel in")
async def panel_ticket(interaction: discord.Interaction, channel: discord.TextChannel) -> None:
    if not await owner_only(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        message = await channel.send(embed=panels.ticket_panel_embed(), view=panels.TicketPanelView())
    except Exception as exc:
        log.exception("panel post failed")
        eventlog.fire(
            "error",
            "Panel Post Failed",
            fields=[
                ("Channel", channel.mention, True),
                ("By", f"{interaction.user} ({interaction.user.id})", True),
                ("Error", f"{type(exc).__name__}: {exc}", False),
            ],
        )
        await interaction.followup.send("Could not post in that channel.", ephemeral=True)
        return
    await interaction.followup.send(f"Ticket panel posted: {message.jump_url}", ephemeral=True)
    eventlog.fire(
        "panel",
        "Panel Posted",
        description=message.jump_url,
        fields=[
            ("Panel", "Support Ticket", True),
            ("Channel", channel.mention, True),
            ("By", f"{interaction.user} ({interaction.user.id})", True),
        ],
    )


giveaway_group = app_commands.Group(name="giveaway", description="Manage giveaways (owner only)")


def _giveaway_actor(interaction: discord.Interaction) -> str:
    return f"{interaction.user} ({interaction.user.id})"


@giveaway_group.command(name="start", description="Start a giveaway in a channel")
@app_commands.describe(
    channel="Channel to post the giveaway in",
    prize="What is being given away",
    duration="How long it runs: 30m, 2h, 1d, 7d",
    winners="Number of winners (1-20)",
)
async def giveaway_start(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
    prize: str,
    duration: str,
    winners: int = 1,
) -> None:
    if not await owner_only(interaction):
        return
    delta = giveaways.parse_duration(duration)
    if delta is None:
        await interaction.response.send_message(
            "Use a duration like `10m`, `2h`, `1d` or `7d`.", ephemeral=True
        )
        return
    if not (1 <= winners <= giveaways.MAX_WINNERS):
        await interaction.response.send_message(
            f"winners must be between 1 and {giveaways.MAX_WINNERS}.", ephemeral=True
        )
        return
    if not prize.strip() or len(prize) > 200:
        await interaction.response.send_message("prize must be 1-200 characters.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    try:
        record = await giveaways.create_giveaway(channel, prize, delta, winners, interaction.user)
    except Exception as exc:
        log.exception("giveaway start failed")
        eventlog.fire(
            "error",
            "Giveaway Start Error",
            fields=[
                ("By", _giveaway_actor(interaction), True),
                ("Channel", channel.mention, True),
                ("Error", f"{type(exc).__name__}: {exc}", False),
            ],
        )
        await interaction.followup.send(
            "Could not start the giveaway. Check the bot's Send Messages permission there.", ephemeral=True
        )
        return
    await interaction.followup.send(
        f"Giveaway started in {channel.mention}: **{record['prize']}** ({record['winners']} winner(s)).",
        ephemeral=True,
    )


@giveaway_group.command(name="end", description="End a giveaway now and draw winners")
@app_commands.describe(message_id="Message ID of the giveaway")
async def giveaway_end(interaction: discord.Interaction, message_id: str) -> None:
    if not await owner_only(interaction):
        return
    gid = message_id.strip()
    if not gid.isdigit():
        await interaction.response.send_message("message_id must be numeric.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    result = await giveaways.finish_giveaway(gid, actor=interaction.user)
    status = result.get("status")
    if status == "ok":
        record = result["record"]
        winners = record.get("winner_ids") or []
        text = ", ".join(f"<@{w}>" for w in winners) if winners else "no entries"
        await interaction.followup.send(f"Giveaway ended. Winners: {text}", ephemeral=True)
    elif status == "already":
        await interaction.followup.send("That giveaway already ended. Use /giveaway reroll.", ephemeral=True)
    elif status == "cancelled":
        await interaction.followup.send("That giveaway was cancelled.", ephemeral=True)
    elif status == "missing":
        await interaction.followup.send("Giveaway not found for that message ID.", ephemeral=True)
    else:
        await interaction.followup.send("Could not end the giveaway. Try again shortly.", ephemeral=True)


@giveaway_group.command(name="reroll", description="Draw new winners for an ended giveaway")
@app_commands.describe(message_id="Message ID of the giveaway")
async def giveaway_reroll(interaction: discord.Interaction, message_id: str) -> None:
    if not await owner_only(interaction):
        return
    gid = message_id.strip()
    if not gid.isdigit():
        await interaction.response.send_message("message_id must be numeric.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    result = await giveaways.finish_giveaway(gid, reroll=True, actor=interaction.user)
    status = result.get("status")
    if status == "ok":
        record = result["record"]
        winners = record.get("winner_ids") or []
        text = ", ".join(f"<@{w}>" for w in winners) if winners else "no entries"
        await interaction.followup.send(f"Rerolled. New winners: {text}", ephemeral=True)
    elif status == "open":
        await interaction.followup.send("That giveaway is still open. End it first.", ephemeral=True)
    elif status == "missing":
        await interaction.followup.send("Giveaway not found for that message ID.", ephemeral=True)
    else:
        await interaction.followup.send("Could not reroll the giveaway. Try again shortly.", ephemeral=True)


@giveaway_group.command(name="cancel", description="Cancel a giveaway without drawing winners")
@app_commands.describe(message_id="Message ID of the giveaway")
async def giveaway_cancel(interaction: discord.Interaction, message_id: str) -> None:
    if not await owner_only(interaction):
        return
    gid = message_id.strip()
    if not gid.isdigit():
        await interaction.response.send_message("message_id must be numeric.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    result = await giveaways.cancel_giveaway(gid, interaction.user)
    status = result.get("status")
    if status == "ok":
        await interaction.followup.send("Giveaway cancelled.", ephemeral=True)
    elif status == "already":
        await interaction.followup.send("That giveaway already ended or was cancelled.", ephemeral=True)
    elif status == "missing":
        await interaction.followup.send("Giveaway not found for that message ID.", ephemeral=True)
    else:
        await interaction.followup.send("Could not cancel the giveaway. Try again shortly.", ephemeral=True)


@giveaway_group.command(name="list", description="List active giveaways")
async def giveaway_list(interaction: discord.Interaction) -> None:
    if not await owner_only(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    data = await runtime.store().refresh()
    lines: list[str] = []
    for gid, record in (data.get("giveaways") or {}).items():
        if not isinstance(record, dict) or record.get("ended") or record.get("cancelled"):
            continue
        ends = giveaways._parse_iso(record.get("ends_at"))
        stamp = f"<t:{int(ends.timestamp())}:R>" if ends is not None else "—"
        lines.append(
            f"`{gid}` · **{record.get('prize', '?')}** · {len(record.get('entrants') or [])} entries · ends {stamp} · <#{record.get('channel_id')}>"
        )
    eventlog.fire(
        "command",
        "Giveaway List",
        fields=[
            ("By", _giveaway_actor(interaction), True),
            ("Active", str(len(lines)), True),
        ],
    )
    if not lines:
        await interaction.followup.send("No active giveaways.", ephemeral=True)
        return
    embed = discord.Embed(
        title="Active Giveaways",
        colour=giveaways.GIVEAWAY_COLOUR,
        description="\n".join(lines[:25]),
    )
    embed.set_footer(text=f"Faith · {len(lines)} active")
    await interaction.followup.send(embed=embed, ephemeral=True)


bot.tree.add_command(key_group)
bot.tree.add_command(panel_group)
bot.tree.add_command(giveaway_group)


def main() -> None:
    if not config.TOKEN:
        raise SystemExit("DISCORD_TOKEN is missing. Copy .env.example to .env and set the token.")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    bot.run(config.TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
