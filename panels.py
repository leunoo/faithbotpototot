from __future__ import annotations

import logging

import discord

import auth
import config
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
        except Exception:
            log.exception("reset failed")
            await interaction.followup.send(
                "License service is unavailable right now. Try again shortly.",
                ephemeral=True,
            )
            return
        embed = reset_result_embed(code, message, record)
        await interaction.followup.send(embed=embed, ephemeral=True)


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
        except Exception:
            log.exception("download check failed")
            await interaction.followup.send(
                "License service is unavailable right now. Try again shortly.",
                ephemeral=True,
            )
            return

        _, record = auth.find_by_key(data, auth.normalize_key(raw))
        if record is None:
            await interaction.followup.send("Key not found. Check the key and try again.", ephemeral=True)
            return
        if record.get("status") != "active":
            await interaction.followup.send("This key has been revoked.", ephemeral=True)
            return
        if auth.is_expired(record):
            await interaction.followup.send("This key has expired.", ephemeral=True)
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
        except Exception:
            log.exception("redeem failed")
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
