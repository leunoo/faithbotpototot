# Faith Auth Bot

Discord bot + HTTP license service for Faith. Keys are generated, bound to a machine HWID, reset, and verified here. Storage is a single JSON file in this GitHub repository (`data/keys.json`), read/written through the GitHub Contents API. Only the bot owner can manage keys.

## What it does

- **Owner-only key management** via `/key` slash commands (`generate`, `revoke`, `info`, `list`, `reset`). The owner is `OWNER_ID` or, if unset, the Discord application owner.
- **Durations:** `1d`, `3d`, `7d`, `30d`, `lifetime`, `custom` (1–3650 days).
- **HWID binding:** the first successful `/api/v1/auth` binds the client HWID; other machines get `hwid_mismatch` until reset.
- **Reset HWID panel:** `/panel reset #channel` posts a panel + button. Users click **Reset HWID**, enter their license key (required). 15 resets per rolling 7 days per key.
- **Download panel:** `/panel download #channel` posts a panel + button. Users click **Download**, enter their license key (required); the key is checked against the live service, then the bot hands out the loader file (cached 60s). With `SUPABASE_URL` set it serves the file from **Supabase Storage** (`<SUPABASE_URL>/storage/v1/object/public/<SUPABASE_BUCKET>/<SUPABASE_FILE>`, bucket `faith`, file `FaithLoader.exe` by default; private buckets get a 1h signed link when `SUPABASE_SERVICE_KEY` is set). If Supabase is unset or the object is missing it falls back to the **latest GitHub Release** (`/releases/latest`, `DOWNLOAD_ASSET`, else first exe/zip/rar asset, else the release page), then `DOWNLOAD_URL`. Upload/overwrite the file in the bucket and the panel serves it on the next click — no redeploy, no env change.
- **Redeem License panel:** `/panel redeem #channel` posts a panel + button. Users click **Redeem License**, submit their key (required); the key is linked to their Discord account (one account per key, once) and they are granted the `REDEEM_ROLE_ID` role (default `1573814121516765317`). The bot needs **Manage Roles** and its own role must sit above the redeem role.
- **Support ticket panel:** `/panel ticket #channel` posts a panel + **Open Ticket** button. Clicking it opens a modal (subject + details) and creates a private `ticket-<name>` channel with the opener, bot, owner and `TICKET_STAFF_ROLE_ID` (if set) able to see it; the panel channel's category is used unless `TICKET_CATEGORY_ID` is set. One open ticket per user. Each ticket has a **Close Ticket** button (opener, staff role, owner or anyone with Manage Channels); closing optionally posts an embed + `.txt` transcript to `TICKET_LOG_CHANNEL_ID` and deletes the channel. The bot needs **Manage Channels**. All three `TICKET_*` env vars are optional.
- **Audit log:** every event is posted as an embed to channel `1586497601417781288` (hardcoded `LOG_CHANNEL_ID` default in `config.py`, override with the env var if ever needed): key created/revoked, logins (success + failure with key prefix, device fingerprint, IP), failed/crack attempts (`invalid_key`, `bad_hwid`, rate-limited, failed `/api/v1/check`), HWID resets (panel + owner command) and denials, redeem results, loader downloads (granted/denied), tickets opened/closed, panel posts, bot online, member welcomes (join) and goodbyes (leave). Enabling the **Server Members Intent** in the Discord developer portal is required for welcome/goodbye events. If the bot cannot post in the log channel it logs the exception and the rest of the flow continues.
- **Giveaways:** owner-only `/giveaway start #channel prize duration winners`, `/giveaway end <message_id>`, `/giveaway reroll <message_id>`, `/giveaway cancel <message_id>`, `/giveaway list`. Posts a gold **GIVEAWAY** embed with an **Enter** button (persistent custom ID `faith:giveaway:enter`); entries are stored in `giveaways` inside `data/keys.json` so they survive restarts. A background scheduler (15 s tick) draws winners when the timer runs out, edits the embed (status Ended + winners + disabled button), announces the winners in the channel, and logs every step (started, entry, ended, rerolled, cancelled, errors) to the audit channel. `duration` accepts `30s`, `10m`, `2h`, `1d`, `7d`; winners 1-20.
- **Audit log extensions:** `/key info`, `/key list`, failed lookups, store/API errors (bad request, unknown endpoint, timeout, storage down, 500s, status endpoint failure, command errors), ticket denials and create/delete failures, giveaway events, and panel-post failures are all posted to the log channel alongside the original key/login/reset/redeem/download/ticket/welcome/goodbye events.
- **HTTP API + UptimeRobot:** `GET /`, `/health`, `/healthz`, `/ping` return `200 ok` — point an UptimeRobot HTTP(s) monitor at `https://<your-service>.onrender.com/health` (keyword `ok`). `/api/v1/status` returns JSON stats.
- **Storage:** `data/keys.json` in `leunoo/faithbotpototot` on branch `main` through the GitHub Contents API (`GITHUB_TOKEN` needs Contents read/write on that repo). Keys are stored as SHA-256 hashes, never plaintext. Without `GITHUB_TOKEN` the bot falls back to `local_data/keys.json` for local testing.

## API

`POST /api/v1/auth`

```json
{ "key": "FAITH-XXXXX-XXXXX-XXXXX-XXXXX", "hwid": "a1b2c3...32hex" }
```

Responses:

```json
{ "ok": true, "valid": true, "plan": "30d", "days": 30, "lifetime": false,
  "expires_at": "2027-01-25T12:00:00+00:00", "hwid_bound": true, "resets_left": 15 }
```

Errors: `401 invalid_key`, `403 revoked`, `403 expired`, `409 hwid_mismatch`, `429 rate_limited`, `503 storage_unavailable` (all with `ok:false`, `code`, `message`).

`POST /api/v1/check` — same body, read-only status check.

## Setup

```powershell
cd faithbot
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
# edit .env: DISCORD_TOKEN, GITHUB_TOKEN, OWNER_ID, GUILD_ID, DOWNLOAD_URL
python main.py
```

Discord application setup: enable the **Message Content** intent is not required; invite with `bot` + `applications.commands` scopes and permissions View Channels, Send Messages, Embed Links, Attach Files.

`GITHUB_TOKEN`: fine-grained PAT scoped to `leunoo/faithbotpototot` with **Contents: Read and write**. Put it in `.env` / Render env vars only — never commit it.

## Deploy (Render + UptimeRobot)

1. Push this folder to `leunoo/faithbotpototot` (branch `main`). `render.yaml` is picked up as a Blueprint.
2. In Render set `DISCORD_TOKEN`, `GITHUB_TOKEN`, `OWNER_ID` (optional), `GUILD_ID` (optional), `HWID_PEPPER`; optionally `DOWNLOAD_ASSET` (default `FaithLoader.exe`) and `DOWNLOAD_URL` (fallback only).
3. Note the service URL, e.g. `https://faithbotpototot.onrender.com`.
4. UptimeRobot: add an HTTP(s) monitor for `https://faithbotpototot.onrender.com/health`, keyword `ok`, interval 5 minutes (free tier). The health endpoint keeps answering even while GitHub is slow.
5. Client: the loader posts to `https://faithbotpototot.onrender.com/api/v1/auth` by default. If your service has a different hostname, change `kAuthUrl` in `kerosene/Source/Core/WebAuth/BotAuth.h` or set the `FAITH_AUTH_URL` environment variable on the client machine.

## Shipping a loader update

Create a Release on `leunoo/faithbotpototot` (e.g. tag `v1.2`), attach the loader as `FaithLoader.exe`, publish. The Download panel picks up the new asset within 60 seconds. Asset matching is case-insensitive; if the file has another name, set `DOWNLOAD_ASSET` to it.

## Commands

| Command | Who | What |
| --- | --- | --- |
| `/key generate duration:<plan> [days] [user] [note]` | owner | Create key (ephemeral reply, plaintext shown once) |
| `/key revoke key:<key>` | owner | Disable a key |
| `/key info key:<key>` | owner | Plan, expiry, account, device fingerprint, resets left |
| `/key list [user]` | owner | List keys (optional account filter) |
| `/key reset key:<key>` | owner | Unbind device, does not count toward weekly resets |
| `/panel reset channel:<#channel>` | owner | Post HWID reset panel |
| `/panel download channel:<#channel>` | owner | Post download panel |
| `/panel redeem channel:<#channel>` | owner | Post Redeem License panel (links key + grants role) |
| `/panel ticket channel:<#channel>` | owner | Post the support ticket panel (Open Ticket button) |
| `/giveaway start channel:<#channel> prize:<text> duration:<30m/2h/1d> winners:<n>` | owner | Start a giveaway with an Enter button |
| `/giveaway end message_id:<id>` | owner | End a giveaway now and draw winners |
| `/giveaway reroll message_id:<id>` | owner | Draw new winners for an ended giveaway |
| `/giveaway cancel message_id:<id>` | owner | Cancel a giveaway without drawing |
| `/giveaway list` | owner | List active giveaways |

Non-owner users get "Only the bot owner can manage keys."
