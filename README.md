# Roblox Community Sales Tracker

Lightweight, zero-dependency Python tracker that monitors Roblox community (group) sales and sends real-time push alerts to **iPhone (Bark)** and **Discord**.

## Features

- **Instant Alerts:** Sends clean, Shopify-style sale alerts (`Roblox` — `<Group Name> has a new order: <Item Name>`) to **iPhone (Bark)** and **Discord** (with item links and Discord thumbnails).
- **Unlimited Groups:** Track one group or as many Roblox communities as you want in a single `.env` (`ROBLOX_GROUP_IDS=111,222,333`), with each group's name automatically fetched from Roblox.
- **Custom iPhone Ringtone & Volume:** Supports Bark custom sounds (`BARK_SOUND`), time-sensitive notifications, and critical alerts (`BARK_VOLUME`).
- **No Notification Floods:** Uses SQLite (`data/sales.db`) to deduplicate sales. On first run, restart, or reconnect, missed backlog sales are recorded silently without spamming your phone.
- **Cookie Expiration Alerts:** Automatically alerts you (with a 6-hour cooldown) if Roblox returns HTTP 401/403 so you know when to refresh your cookie, and sends a recovery alert once fixed.
- **Rate-Limit Aware:** Respects Roblox HTTP 429 `Retry-After` headers and backs off cleanly on transient network errors.
- **Zero Dependencies:** Uses only the Python 3.10+ standard library — no `pip install` required.

---

## Requirements

- **Python 3.10+** (with zero extra packages to install) **OR** **Docker** (with Docker Compose)
- A **Roblox alt account** added to every community you want to track with the **View group funds** permission
- At least one notification target:
  - **iPhone:** [Bark - Customed Notifications](https://apps.apple.com/app/bark-customed-notifications/id1403753865) (free on the iOS App Store)
  - **Discord:** A webhook URL from any Discord server you manage

---

## Security First

> **Never put your main Roblox account's `.ROBLOSECURITY` cookie on a server.**

Instead:
1. Create a fresh **alt account** with no Robux or valuable items.
2. Add the alt to your Roblox community in a custom role with **only** the **View group funds** (revenue/sales) permission enabled.
3. Grab the `.ROBLOSECURITY` cookie from that alt account (ideally in an incognito window, then close the window without clicking "Log Out" so the session stays valid).
4. Keep your `.env` file private — it is ignored by `.gitignore` and `.dockerignore`.

---

## Quick Start

### 1. Download the project

Clone the repository or click **Code -> Download ZIP** on GitHub and extract it, then open a terminal inside the folder:

```bash
git clone https://github.com/Foxelites/Roblox-Sales-Tracker.git
cd Roblox-Sales-Tracker
```

### 2. Create your `.env` file

**macOS / Linux:**
```bash
cp .env.example .env
```

**Windows (PowerShell / CMD):**
```powershell
copy .env.example .env
```

Open `.env` in any text editor and fill in:
- `ROBLOX_GROUP_IDS` — One or more comma-separated numeric group IDs from your Roblox community URLs (`https://www.roblox.com/communities/<ID>/...`), e.g. `123456789` or `123456789,987654321`.
- `ROBLOX_COOKIE` — The `.ROBLOSECURITY` cookie from your read-only alt account (make sure the alt is in every group you list with **View group funds** enabled).
- At least one notification target (`BARK_URL` and/or `DISCORD_WEBHOOK_URL`).

### 3. Set up notification targets

#### iPhone Push Notifications (Bark)
1. Install **Bark - Customed Notifications** from the iOS App Store.
2. Open the app and copy your personal push URL (looks like `https://api.day.app/<your-key>`).
3. Paste it into `BARK_URL` in `.env`.
4. *(Optional)* Upload a custom ringtone in the Bark app and set its name in `BARK_SOUND`.

#### Discord Webhook
1. Open your Discord server -> **Server Settings** -> **Integrations** -> **Webhooks** -> **New Webhook**.
2. Choose the channel for sales alerts and click **Copy Webhook URL**.
3. Paste it into `DISCORD_WEBHOOK_URL` in `.env`.

### 4. Send a test notification

```bash
python3 tracker.py --test-notify
# On Windows, you may need `python tracker.py --test-notify`
```

### 5. Start tracking

#### Option A: Plain Python (macOS / Linux / Windows)
```bash
python3 tracker.py
```

#### Option B: Docker Compose (recommended for 24/7 servers)
```bash
docker compose up -d --build
docker compose logs -f
```

#### Option C: Linux `systemd` service
See the instructions at the top of [`roblox-sales-tracker.service`](roblox-sales-tracker.service).

---

## Configuration Reference

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `ROBLOX_GROUP_IDS` | Yes | *(none)* | One or more comma-separated numeric group IDs (`ROBLOX_GROUP_ID` also works) |
| `ROBLOX_GROUP_NAMES` | No | *(auto-fetched)* | Optional custom names as `id:Name,id2:Name2` (`ROBLOX_GROUP_NAME` also works for 1 group) |
| `ROBLOX_COOKIE` | Yes | *(none)* | `.ROBLOSECURITY` cookie of a read-only alt account |
| `POLL_INTERVAL_SECONDS` | No | `15` | Poll frequency in seconds (clamped between `10` and `3600`) |
| `BARK_URL` | One of Bark/Discord | *(empty)* | Bark push URL (`https://api.day.app/<key>`) |
| `BARK_SOUND` | No | *(empty)* | Bark ringtone name |
| `BARK_GROUP` | No | `Sales` | iOS notification group name |
| `BARK_LEVEL` | No | `timeSensitive` | Bark delivery level: `active`, `timeSensitive`, or `critical` |
| `BARK_VOLUME` | No | *(empty)* | Optional volume `0`–`10` (forces `level=critical` when set) |
| `DISCORD_WEBHOOK_URL` | One of Bark/Discord | *(empty)* | Discord webhook URL |
| `MIN_ROBUX_ALERT` | No | `0` | Only alert for sales with at least this much net Robux |
| `MAX_ALERT_AGE_MINUTES` | No | `2` | Silently skip alerting sales older than N minutes (`0` disables) |
| `DB_PATH` | No | `data/sales.db` | Path to the SQLite database file |

---

## CLI Commands

```bash
# Run continuously (default)
python3 tracker.py

# Use a custom .env file path
python3 tracker.py --env /path/to/.env

# Send a preview sale notification to Bark & Discord
python3 tracker.py --test-notify

# Run a single poll cycle and exit
python3 tracker.py --once

# View today, 7-day, all-time totals and recent sales from SQLite
python3 tracker.py --stats
```

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## License

[MIT](LICENSE)
