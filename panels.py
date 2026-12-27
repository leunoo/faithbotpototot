from __future__ import annotations

import io
import logging
import re

import discord

import auth
import config
import eventlog
import releases
import runtime

log = logging.getLogger("faith.panels")

BRAND = 0xE8A0B4
OK = 0x57F287
FAIL = 0xED4245


def _brand(embed: discord.Embed, enabled: bool = True) -> discord.Embed:
    embed.set_footer(text="Faith · License Service")
    return embed


def reset_panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title="Faith HWID reset",
        colour=OK,
        description=(
            "Click **Reset HWID** below and submit your license key.\n"
            "Your hardware lock is cleared **instantly** — no ticket or staff wait.\n"
            "Then launch the loader on the new machine and it binds there.\n\n"
            f"**{config.RESET_LIMIT_PER_WEEK} resets per week** per license account."
        ),
    )
    return _brand(embed)


def download_panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title="Faith download",
        colour=BRAND,
        description=(
            "Click **Download** below and submit your license key.\n"
            "Keys are checked against the live license service, then the latest\n"
            "Faith loader release is handed out.\n\n"
            "One key works on one device at a time."
        ),
    )
    return _brand(embed)


def redeem_panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title="License Redemption",
        colour=BRAND,
        description=(
            "Click below to redeem your key and claim your role.\n"
            "Each license can only be claimed once."
        ),
    )
    return _brand(embed)


def redeem_result_embed(
    code: int, message: str, record: dict | None, role_note: str = ""
) -> discord.Embed:
    ok = code == 200 and record is not None
    description = message + (f"\n{role_note}" if role_note else "")
    embed = discord.Embed(
        title="License Redeemed" if ok else "Redeem Failed",
        colour=OK if ok else FAIL,
        description=description,
    )
    if record is not None:
        view = auth.public_view("panel", record)
        expiry = "Lifetime" if view["lifetime"] else (view["expires_at"] or "—")
        embed.add_field(name="Plan", value=str(view["plan"]), inline=True)
        embed.add_field(name="Expires", value=expiry, inline=True)
        embed.add_field(
            name="Account",
            value=f"<@{view['discord_id']}>" if view["discord_id"] else "unlinked",
            inline=True,
        )
    return _brand(embed)


def reset_result_embed(code: int, message: str, record: dict | None) -> discord.Embed:
    ok = code == 200 and record is not None and "reset" in message.lower() and "nothing" not in message.lower()
    embed = discord.Embed(
        title="HWID Reset" if ok else "HWID Reset Failed",
        colour=OK if ok else FAIL,
        description=message,
    )
    if record is not None:
        view = auth.public_view("panel", record)
        expiry = "Lifetime" if view["lifetime"] else (view["expires_at"] or "—")
        embed.add_field(name="Plan", value=str(view["plan"]), inline=True)
        embed.add_field(name="Expires", value=expiry, inline=True)
        embed.add_field(name="Resets left this week", value=str(view["resets_left"]), inline=True)
        if view["hwid_bound"]:
            embed.add_field(name="Device", value=view["hwid_fingerprint"] or "bound", inline=True)
    return _brand(embed)


def _user_tag(user: discord.abc.User) -> str:
    return f"{user} ({getattr(user, 'id', '?')})"


def _key_mask(raw: str) -> str:
    key = auth.normalize_key(raw)
    return auth.key_prefix(key) if key else "—"


def log_reset_result(
    user: discord.abc.User,
    code: int,
    message: str,
    record: dict | None,
    source: str = "panel",
) -> None:
    ok = code == 200 and record is not None and "reset" in message.lower() and "nothing" not in message.lower()
    fields = [
        ("User", _user_tag(user), True),
        ("Source", source, True),
        ("Result", message, False),
    ]
    if record is not None:
        view = auth.public_view("panel", record)
        fields += [
            ("Key ID", f"`{view['id']}`", True),
            ("Account", f"<@{view['discord_id']}>" if view["discord_id"] else "unlinked", True),
            ("Resets left", str(view["resets_left"]), True),
        ]
    eventlog.fire(
        "reset" if ok else "reset_fail",
        "HWID Reset" if ok else "HWID Reset Failed",
        fields=fields,
    )


def log_redeem_result(
    user: discord.abc.User,
    raw_key: str,
    code: int,
    message: str,
    record: dict | None,
    role_note: str = "",
) -> None:
    ok = code == 200 and record is not None
    fields = [
        ("User", _user_tag(user), True),
        ("Key", f"`{_key_mask(raw_key)}`", True),
        ("Result", message + (f"\n{role_note}" if role_note else ""), False),
    ]
    if record is not None:
        view = auth.public_view("panel", record)
        fields += [
            ("Key ID", f"`{view['id']}`", True),
            ("Plan", str(view["plan"]), True),
            ("Expires", "Lifetime" if view["lifetime"] else (view["expires_at"] or "—"), True),
        ]
    eventlog.fire(
        "redeem" if ok else "redeem_fail",
        "License Redeemed" if ok else "Redeem Failed",
        fields=fields,
    )


class ResetModal(discord.ui.Modal, title="Reset HWID"):
    ident = discord.ui.TextInput(
        label="License key",
        required=True,
        max_length=64,
        placeholder="FAITH-XXXXX-XXXXX-XXXXX-XXXXX",
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        caller = interaction.user.id
        is_owner = caller == runtime.owner_id()
        ident = str(self.ident.value or "")

        def mutate(data: dict):
            code, message, record = auth.reset_hwid(data, caller, is_owner, ident)
            return (code, message, record), (code == 200 and record is not None)

        try:
            code, message, record = await runtime.store().update(mutate)
        except Exception as exc:
            log.exception("reset failed")
            eventlog.fire(
                "error",
                "Reset Service Error",
                fields=[
                    ("User", _user_tag(interaction.user), True),
                    ("Error", f"{type(exc).__name__}: {exc}", False),
                ],
            )
            await interaction.followup.send(
                "License service is unavailable right now. Try again shortly.",
                ephemeral=True,
            )
            return
        embed = reset_result_embed(code, message, record)
        await interaction.followup.send(embed=embed, ephemeral=True)
        log_reset_result(interaction.user, code, message, record, source="reset panel")


class DownloadModal(discord.ui.Modal, title="Download"):
    ident = discord.ui.TextInput(
        label="License key",
        required=True,
        max_length=64,
        placeholder="FAITH-XXXXX-XXXXX-XXXXX-XXXXX",
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        raw = str(self.ident.value or "").strip()
        try:
            data = await runtime.store().refresh()
        except Exception as exc:
            log.exception("download check failed")
            eventlog.fire(
                "error",
                "Download Service Error",
                fields=[
                    ("User", _user_tag(interaction.user), True),
                    ("Error", f"{type(exc).__name__}: {exc}", False),
                ],
            )
            await interaction.followup.send(
                "License service is unavailable right now. Try again shortly.",
                ephemeral=True,
            )
            return

        digest, record = auth.find_by_key(data, auth.normalize_key(raw))
        if record is None:
            await interaction.followup.send("Key not found. Check the key and try again.", ephemeral=True)
            eventlog.fire(
                "download_fail",
                "Download Denied",
                fields=[
                    ("User", _user_tag(interaction.user), True),
                    ("Key", f"`{_key_mask(raw)}`", True),
                    ("Reason", "Key not found", True),
                ],
            )
            return
        if record.get("status") != "active":
            await interaction.followup.send("This key has been revoked.", ephemeral=True)
            eventlog.fire(
                "download_fail",
                "Download Denied",
                fields=[
                    ("User", _user_tag(interaction.user), True),
                    ("Key", f"`{_key_mask(raw)}`", True),
                    ("Key ID", f"`{digest[:12]}`" if digest else "—", True),
                    ("Reason", "Key revoked", True),
                ],
            )
            return
        if auth.is_expired(record):
            await interaction.followup.send("This key has expired.", ephemeral=True)
            eventlog.fire(
                "download_fail",
                "Download Denied",
                fields=[
                    ("User", _user_tag(interaction.user), True),
                    ("Key", f"`{_key_mask(raw)}`", True),
                    ("Key ID", f"`{digest[:12]}`" if digest else "—", True),
                    ("Reason", "Key expired", True),
                ],
            )
            return

        expiry = "Lifetime" if record.get("lifetime") else (record.get("expires_at") or "—")
        release = await releases.latest_download()
        url = (release or {}).get("url") or config.DOWNLOAD_URL
        tag = (release or {}).get("tag") or "latest"
        file_name = (release or {}).get("file") or ""
        embed = discord.Embed(
            title="Faith Loader",
            colour=BRAND,
            description=f"[Click here to download]({url})\n\nKey verified against the license service.",
        )
        embed.add_field(name="Plan", value=str(record.get("plan")), inline=True)
        embed.add_field(name="Expires", value=expiry, inline=True)
        embed.add_field(name="Release", value=tag, inline=True)
        if file_name:
            embed.add_field(name="File", value=file_name, inline=True)
        await interaction.followup.send(embed=_brand(embed), ephemeral=True)
        eventlog.fire(
            "download",
            "Loader Downloaded",
            description=url,
            fields=[
                ("User", _user_tag(interaction.user), True),
                ("Key", f"`{_key_mask(raw)}`", True),
                ("Key ID", f"`{digest[:12]}`" if digest else "—", True),
                ("Plan", str(record.get("plan")), True),
                ("Expires", expiry, True),
                ("Release", tag, True),
                ("File", file_name or "—", True),
            ],
        )


class RedeemModal(discord.ui.Modal, title="Redeem License"):
    ident = discord.ui.TextInput(
        label="License key",
        required=True,
        max_length=64,
        placeholder="FAITH-XXXXX-XXXXX-XXXXX-XXXXX",
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        caller = interaction.user.id
        raw = str(self.ident.value or "")

        def mutate(data: dict):
            code, message, record, changed = auth.redeem_key(data, caller, raw)
            return (code, message, record), changed

        try:
            code, message, record = await runtime.store().update(mutate)
        except Exception as exc:
            log.exception("redeem failed")
            eventlog.fire(
                "error",
                "Redeem Service Error",
                fields=[
                    ("User", _user_tag(interaction.user), True),
                    ("Error", f"{type(exc).__name__}: {exc}", False),
                ],
            )
            await interaction.followup.send(
                "License service is unavailable right now. Try again shortly.",
                ephemeral=True,
            )
            return

        role_note = ""
        if code == 200 and record is not None:
            role = interaction.guild.get_role(config.REDEEM_ROLE_ID) if interaction.guild else None
            if role is None:
                role_note = "Role not assigned — the redeem role could not be found in this server."
            else:
                try:
                    if role not in interaction.user.roles:
                        await interaction.user.add_roles(role, reason="Faith license redeemed")
                    role_note = f"Role granted: {role.mention}"
                except discord.Forbidden:
                    role_note = "Key linked, but the bot could not assign the role (needs Manage Roles, role above the target)."
                except discord.HTTPException:
                    log.exception("redeem role assign failed")
                    role_note = "Key linked, but assigning the role failed. Try again shortly."
        embed = redeem_result_embed(code, message, record, role_note)
        await interaction.followup.send(embed=embed, ephemeral=True)
        log_redeem_result(interaction.user, raw, code, message, record, role_note)


class ResetPanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Reset HWID",
        emoji="🔄",
        style=discord.ButtonStyle.primary,
        custom_id="faith:panel:reset",
    )
    async def reset_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(ResetModal())


class DownloadPanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Download",
        emoji="⬇️",
        style=discord.ButtonStyle.success,
        custom_id="faith:panel:download",
    )
    async def download_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(DownloadModal())


class RedeemPanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Redeem License",
        emoji="🔑",
        style=discord.ButtonStyle.secondary,
        custom_id="faith:panel:redeem",
    )
    async def redeem_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(RedeemModal())


# --- support tickets -------------------------------------------------------

TICKET_TOPIC_PREFIX = "faith-ticket:"
TICKET_HISTORY_LIMIT = 200


def ticket_panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title="Faith Support",
        colour=BRAND,
        description=(
            "Need help with a key, a reset or the loader?\n"
            "Click **Open Ticket** below and describe the issue.\n\n"
            "A private channel is created for you and the staff team."
        ),
    )
    return _brand(embed)


def ticket_opener_id(channel: discord.abc.GuildChannel | discord.Thread | None) -> int | None:
    topic = getattr(channel, "topic", None) or ""
    if not topic.startswith(TICKET_TOPIC_PREFIX):
        return None
    try:
        return int(topic[len(TICKET_TOPIC_PREFIX):])
    except ValueError:
        return None


def ticket_embed(member: discord.Member, subject: str, details: str) -> discord.Embed:
    embed = discord.Embed(
        title="Ticket",
        colour=BRAND,
        description=details[:4000],
    )
    embed.add_field(name="Opened by", value=member.mention, inline=True)
    embed.add_field(name="Subject", value=subject[:1024], inline=True)
    embed.add_field(name="User ID", value=str(member.id), inline=True)
    return _brand(embed)


def _ticket_channel_name(member: discord.Member) -> str:
    stem = re.sub(r"[^a-z0-9-]+", "-", member.name.lower()).strip("-") or "user"
    return f"ticket-{stem}"[:100]


class TicketModal(discord.ui.Modal, title="Open Ticket"):
    subject = discord.ui.TextInput(
        label="Subject",
        required=True,
        max_length=100,
        placeholder="Brief summary of the issue",
    )
    details = discord.ui.TextInput(
        label="Details",
        required=True,
        max_length=1000,
        style=discord.TextStyle.paragraph,
        placeholder="What happened? Include error text or your license key prefix.",
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send("Tickets only work inside a server.", ephemeral=True)
            return
        member = guild.get_member(interaction.user.id)
        if member is None:
            await interaction.followup.send("Could not resolve your server membership.", ephemeral=True)
            return

        topic = f"{TICKET_TOPIC_PREFIX}{member.id}"
        existing = next(
            (c for c in guild.text_channels if (c.topic or "") == topic),
            None,
        )
        if existing is not None:
            await interaction.followup.send(
                f"You already have an open ticket: {existing.mention}", ephemeral=True
            )
            eventlog.fire(
                "ticket_open_fail",
                "Ticket Not Opened",
                fields=[
                    ("User", _user_tag(member), True),
                    ("Reason", "Already has an open ticket", True),
                    ("Existing", existing.mention, True),
                ],
            )
            return

        category = guild.get_channel(config.TICKET_CATEGORY_ID) if config.TICKET_CATEGORY_ID else None
        if not isinstance(category, discord.CategoryChannel):
            panel_channel = interaction.channel
            parent_id = getattr(panel_channel, "category_id", None)
            category = guild.get_channel(parent_id) if parent_id else None
            if not isinstance(category, discord.CategoryChannel):
                category = None

        staff = guild.get_role(config.TICKET_STAFF_ROLE_ID) if config.TICKET_STAFF_ROLE_ID else None
        overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            member: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                attach_files=True,
                embed_links=True,
                read_message_history=True,
            ),
            guild.me: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                manage_channels=True,
                manage_messages=True,
                read_message_history=True,
                attach_files=True,
                embed_links=True,
            ),
        }
        if staff is not None:
            overwrites[staff] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True,
                embed_links=True,
                manage_messages=True,
            )

        try:
            channel = await guild.create_text_channel(
                name=_ticket_channel_name(member),
                category=category,
                topic=topic,
                overwrites=overwrites,
                reason=f"Faith ticket opened by {member} ({member.id})",
            )
        except discord.Forbidden as exc:
            log.exception("ticket create forbidden")
            eventlog.fire(
                "ticket_open_fail",
                "Ticket Create Forbidden",
                fields=[
                    ("User", _user_tag(member), True),
                    ("Error", f"{type(exc).__name__}: {exc}", False),
                ],
            )
            await interaction.followup.send(
                "The bot needs **Manage Channels** to open tickets. Tell staff to check its permissions.",
                ephemeral=True,
            )
            return
        except discord.HTTPException as exc:
            log.exception("ticket create failed")
            eventlog.fire(
                "ticket_open_fail",
                "Ticket Create Failed",
                fields=[
                    ("User", _user_tag(member), True),
                    ("Error", f"{type(exc).__name__}: {exc}", False),
                ],
            )
            await interaction.followup.send("Could not open the ticket. Try again shortly.", ephemeral=True)
            return

        subject = str(self.subject.value or "").strip()
        details = str(self.details.value or "").strip()
        ping = member.mention + (f" {staff.mention}" if staff is not None else "")
        try:
            await channel.send(
                content=ping,
                embed=ticket_embed(member, subject, details),
                view=TicketControlView(),
                allowed_mentions=discord.AllowedMentions(users=True, roles=True),
            )
        except discord.HTTPException as exc:
            log.exception("ticket intro message failed")
            eventlog.fire(
                "ticket_open_fail",
                "Ticket Intro Message Failed",
                fields=[
                    ("User", _user_tag(member), True),
                    ("Channel", f"#{channel.name} ({channel.id})", True),
                    ("Error", f"{type(exc).__name__}: {exc}", False),
                ],
            )
        await interaction.followup.send(f"Ticket opened: {channel.mention}", ephemeral=True)
        eventlog.fire(
            "ticket_open",
            "Ticket Opened",
            description=details[:1000],
            fields=[
                ("Opener", _user_tag(member), True),
                ("Subject", subject or "—", True),
                ("Channel", f"#{channel.name} ({channel.id})", True),
                ("Staff pinged", staff.mention if staff is not None else "—", True),
            ],
        )


class TicketPanelView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Open Ticket",
        emoji="🎫",
        style=discord.ButtonStyle.primary,
        custom_id="faith:panel:ticket",
    )
    async def open_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(TicketModal())


class TicketControlView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Close Ticket",
        emoji="🔒",
        style=discord.ButtonStyle.danger,
        custom_id="faith:ticket:close",
    )
    async def close_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        channel = interaction.channel
        guild = interaction.guild
        if guild is None or not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("Tickets can only be closed inside a ticket channel.", ephemeral=True)
            return

        opener_id = ticket_opener_id(channel)
        member = interaction.user if isinstance(interaction.user, discord.Member) else None
        staff = guild.get_role(config.TICKET_STAFF_ROLE_ID) if config.TICKET_STAFF_ROLE_ID else None
        is_staff = (
            interaction.user.id == runtime.owner_id()
            or (staff is not None and member is not None and staff in member.roles)
            or (member is not None and member.guild_permissions.manage_channels)
        )
        if opener_id is not None and interaction.user.id != opener_id and not is_staff:
            await interaction.response.send_message(
                "Only the ticket opener or staff can close this ticket.", ephemeral=True
            )
            eventlog.fire(
                "ticket_denied",
                "Ticket Close Denied",
                fields=[
                    ("User", _user_tag(interaction.user), True),
                    ("Channel", f"#{channel.name} ({channel.id})", True),
                    ("Opener", f"<@{opener_id}>" if opener_id else "unknown", True),
                ],
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        lines: list[str] = []
        try:
            async for msg in channel.history(limit=TICKET_HISTORY_LIMIT, oldest_first=True):
                body = (msg.content or "").replace("\r", "")
                if msg.embeds:
                    titles = ", ".join(e.title or "embed" for e in msg.embeds)
                    body = (body + f" [embed: {titles}]").strip()
                if msg.attachments:
                    body = (body + " " + " ".join(a.filename for a in msg.attachments)).strip()
                body = body.replace("\n", " ")[:400]
                lines.append(f"[{msg.created_at:%Y-%m-%d %H:%M UTC}] {msg.author}: {body}")
        except discord.HTTPException:
            log.exception("ticket history fetch failed")
        transcript = "\n".join(lines) or "(no messages)"
        opener_text = f"<@{opener_id}>" if opener_id else "unknown"

        log_channel = guild.get_channel(config.TICKET_LOG_CHANNEL_ID) if config.TICKET_LOG_CHANNEL_ID else None
        if isinstance(log_channel, discord.TextChannel):
            embed = discord.Embed(
                title="Ticket Closed",
                colour=BRAND,
                description=f"**Channel:** #{channel.name}\n**Opener:** {opener_text}\n**Closed by:** {interaction.user.mention}",
            )
            embed.set_footer(text=f"Faith · {len(lines)} message(s)")
            try:
                await log_channel.send(
                    embed=embed,
                    file=discord.File(io.BytesIO(transcript.encode("utf-8")), filename=f"{channel.name}.txt"),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:
                log.exception("ticket transcript send failed")

        eventlog.fire(
            "ticket_close",
            "Ticket Closed",
            fields=[
                ("Opener", opener_text, True),
                ("Closed by", _user_tag(interaction.user), True),
                ("Channel", f"#{channel.name} ({channel.id})", True),
                ("Messages", str(len(lines)), True),
                ("Transcript channel", log_channel.mention if isinstance(log_channel, discord.TextChannel) else "not set", True),
            ],
        )

        try:
            await interaction.followup.send("Ticket closed.", ephemeral=True)
        except Exception:
            pass
        try:
            await channel.delete(reason=f"Faith ticket closed by {interaction.user} ({interaction.user.id})")
        except discord.HTTPException as exc:
            log.exception("ticket channel delete failed")
            eventlog.fire(
                "error",
                "Ticket Delete Failed",
                fields=[
                    ("Channel", f"#{channel.name} ({channel.id})", True),
                    ("Closed by", _user_tag(interaction.user), True),
                    ("Error", f"{type(exc).__name__}: {exc}", False),
                ],
            )
            try:
                await interaction.followup.send(
                    "Could not delete the ticket channel. Check Manage Channels permission.", ephemeral=True
                )
            except Exception:
                pass
