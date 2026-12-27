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
        self.http_server = http_api.start_server()
        await _sync_commands(self)

    async def close(self) -> None:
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
    except Exception:
        log.exception("revoke failed")
        await interaction.followup.send("Could not revoke the key. Try again.", ephemeral=True)
        return
    if record is None:
        await interaction.followup.send("Key not found.", ephemeral=True)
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
    _, record = auth.find_by_key(data, auth.normalize_key(key))
    if record is None:
        await interaction.followup.send("Key not found.", ephemeral=True)
        return
    await interaction.followup.send(embed=_record_embed("License Key Info", record), ephemeral=True)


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
        return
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
    except Exception:
        log.exception("reset failed")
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
    except Exception:
        log.exception("panel post failed")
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
    except Exception:
        log.exception("panel post failed")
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
    except Exception:
        log.exception("panel post failed")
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
    except Exception:
        log.exception("panel post failed")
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


bot.tree.add_command(key_group)
bot.tree.add_command(panel_group)


def main() -> None:
    if not config.TOKEN:
        raise SystemExit("DISCORD_TOKEN is missing. Copy .env.example to .env and set the token.")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    bot.run(config.TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
