# PriceWatch: NSE & BSE price alerts

A self-hosted Indian stock market tracker. You set a target price, and a background worker on the server keeps checking it. When the target is hit, it alerts you by Telegram message, Telegram voice call, phone push, email, a loud looping alarm in the browser and, optionally, a real phone call or WhatsApp. The checking continues when your browser or computer is closed, as long as the server is running.

- **Stack:** FastAPI + SQLAlchemy (SQLite, ready for PostgreSQL), plain HTML/CSS/JavaScript with Chart.js and Lucide icons, and Server-Sent Events for live updates.
- **Price data:** free. It comes from Angel One SmartAPI (official, needs a free account) or from the public NSE/BSE website (unofficial, no account).
- **Honest data labels:** every price carries its source and a timestamp, labelled `LIVE`, `CLOSED`, `STALE`, `END OF DAY` or `SIMULATED`. The app never invents a price. A price that is too old never fires an alert.

---

## Contents

1. [What it does](#1-what-it-does)
2. [How it works (architecture and data flow)](#2-how-it-works)
3. [What is free and what is paid](#3-what-is-free-and-what-is-paid)
4. [Setup on Windows (PowerShell)](#4-setup-on-windows-powershell)
5. [Choose your price source](#5-choose-your-price-source)
6. [Set up notifications](#6-set-up-notifications)
7. [Test everything without waiting for the market](#7-test-mode)
8. [Run it 24/7 for free](#8-run-it-247)
9. [API reference](#9-api-reference)
10. [Troubleshooting](#10-troubleshooting)
11. [Project structure](#11-project-structure)
12. [Limits you should know about](#12-limits-you-should-know-about)

---

## 1. What it does

| Page | What you get |
|---|---|
| **Dashboard** | NIFTY 50, NIFTY NEXT 50, NIFTY BANK, SENSEX, NIFTY IT, NIFTY MIDCAP 100 and NIFTY SMALLCAP 100 with value, change, previous close, day high/low and market status. Also your alerts as price ladders, top gainers/losers/most active, recent triggers and monitor health. |
| **All companies** | Every equity listed on NSE and BSE, downloaded from the exchanges' own lists and refreshed weekly. Includes search, sort by price, change, volume or market cap, filters by sector and exchange, and gainers, losers and most-active views. |
| **Search stocks** | Autocomplete by name, NSE symbol or BSE code. Shows price, previous close, open, high, low, 52-week range, volume, market cap and sector, with a chart for 1D, 1W, 1M, 3M, 6M, 1Y and 5Y. |
| **My watchlist** | The stocks you follow. While the market is open, the server records their prices for the 1-day chart. |
| **Price alerts** | Alert types: above, below, reaches exactly, rises by %, falls by %. Choose channels per alert, fire once or every time the price crosses (with a cooldown), and have several targets per stock. Alerts can be edited, paused, resumed, re-armed and deleted, and there is a history of every trigger. |
| **Notification history** | Every message, call and alarm, showing the status the provider actually reported (`delivered`, `sent`, `failed` with the error, or `skipped` when not configured). |
| **Settings** | Phone, email, Telegram chat ID, ntfy topic, alarm sound and volume, reminder repeats, call attempts, price source and check intervals. Every channel has a **Send test** button. |

**Reliability rules built in**

- An alert fires **once per crossing**. A database `UPDATE … WHERE armed = 1` makes a double fire impossible, even with two workers.
- A recurring alert re-arms only after the price moves 0.25% back across the target **and** the cooldown has passed. You will not get a call every 15 seconds while the price hovers above your target.
- After a trigger, reminders repeat (every 5 minutes, 2 times by default) until you press **Acknowledge** on the website or in Telegram (button or `/ack`).
- Failed sends are retried twice (after 2 s and 8 s). A notification is marked `delivered` only when the provider confirms it.
- Prices older than 3 minutes are `STALE` and are skipped. The alert shows "market data unavailable" instead of firing on old data.
- `/api/health` returns HTTP 503 if the monitor stops, so a free uptime checker can warn you.

---

## 2. How it works

```
             ┌──────────────── server (your PC or a free cloud VM) ─────────────────┐
             │                                                                      │
 NSE / BSE ──┤──► market_data provider ──► MarketDataService ──► quotes table       │
 Angel One   │    (nse_public / angelone   (cache, fallback,      index_quotes      │
             │     / simulated)             persist, labels)      price_ticks       │
             │                                    ▲                                 │
             │                                    │ every 15 s while open           │
             │                          StockMonitor (background thread)            │
             │                            1. load active alerts                     │
             │                            2. fetch prices (batched)                 │
             │                            3. alert_engine.condition_met?            │
             │                            4. atomic fire -> alert_triggers          │
             │                            5. notification_service.dispatch ──┐      │
             │                            6. reminders / call retries        │      │
             │                                                               ▼      │
             │   Telegram  CallMeBot  ntfy  SMTP  Twilio  WhatsApp  ◄── channels.py │
             │                                                                      │
             │   app_events table ──► /api/events/stream (SSE) ──┐                  │
             │   FastAPI REST API  ◄───────────────────────────┐ │                  │
             └─────────────────────────────────────────────────┼─┼──────────────────┘
                                                               │ │
                                    browser: HTML + JS pages ──┘ └──► alarm sound,
                                    (fetch /api/...)                  popup, desktop
                                                                      notification
```

**Follow one alert from start to finish**

1. On `alerts.html`, `alerts.js` sends `POST /api/alerts` with `{stock_id, condition, target_price, channels…}`.
2. `routes/alerts.py` validates it (`schemas.AlertIn`), stores an `Alert` row with `armed = 1`, and wakes the monitor.
3. `services/stock_monitor.py` → `cycle()` loads all active alerts and groups them by exchange. It asks `MarketDataService.fetch_quotes()` for prices in one batch.
4. The provider (for example `nse_public.py`) downloads the price. `quote_service.persist_quotes()` saves it with its source, `data_status` and exchange timestamp.
5. `alert_engine.condition_met()` compares the price with the target. If the condition is met, `_fire()` runs `UPDATE alerts SET armed = 0 … WHERE id = ? AND armed = 1`. Only one process can win this update. It then creates an `AlertTrigger` row.
6. `notification_service.dispatch()` writes one `NotificationHistory` row per channel and sends them in parallel (thread pool). Each result (`delivered` / `sent` / `failed` / `skipped`) is written back.
7. An `alert_triggered` event goes into `app_events`. Every open browser tab receives it through SSE, and `common.js` starts the looping alarm and shows the popup.
8. When you acknowledge, `acknowledge()` stamps the trigger and broadcasts `alert_acknowledged`. Every tab stops its sound, and pending reminders and calls are cancelled.

**Why the monitor runs on the server, not in the browser:** a browser `setInterval` stops when the tab sleeps, the laptop closes or the internet drops. The server worker keeps a heartbeat in the `worker_heartbeats` table and holds a lease, so only one monitor runs even if you start two.

---

## 3. What is free and what is paid

| Part | Cost | Notes |
|---|---|---|
| This app | Free | Your own code. |
| **Angel One SmartAPI** (prices) | **Free** | Needs a free Angel One demat/trading account. Official API, live prices, auto-login with TOTP. **Recommended.** |
| **NSE/BSE public website** (prices) | Free | No account needed. Unofficial: it can change or block without notice, and NSE's terms restrict automated access. Personal, low-frequency use only. |
| Zerodha Kite Connect / Dhan data API | Paid (about ₹500/month) | Not used. |
| **Telegram message** | **Free** | Best channel: instant, works when your PC is off, and has an Acknowledge button. |
| **Telegram voice call** (CallMeBot) | **Free** | Third-party service that rings your Telegram app and reads the alert aloud. Unofficial: no delivery guarantee. |
| **ntfy push** | **Free** | Phone push that can ring through Do Not Disturb. |
| **Email** (Gmail SMTP) | **Free** | Uses a Gmail App Password. |
| Loud alarm + desktop notification | Free | Only while a PriceWatch tab is open. |
| Twilio phone call | Trial only, then paid | The trial can call only numbers you verify, and plays a trial message first. Calls to India cost money after the trial. |
| WhatsApp Cloud API | Paid per message (Meta pricing) | Official and needs a business setup plus an approved template. The free service-window replies don't apply to alerts. |
| Hosting 24/7 | Free | Oracle Cloud "Always Free" VM, or your own PC/Raspberry Pi left on. |

**A completely free setup that reaches you when your PC is off:** Angel One prices (or the NSE website) with Telegram message, Telegram voice call and ntfy push, running on a free cloud VM.

---

## 4. Setup on Windows (PowerShell)

You need **Python 3.10 or newer** (3.11–3.13 recommended). An Anaconda environment works too.

```powershell
# 1. go to the project folder
cd C:\path\to\indian-stock-alert

# 2. create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1
#   If PowerShell blocks scripts, run this once and then activate again:
#   Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
#   (Anaconda users can instead: conda create -n pricewatch python=3.12; conda activate pricewatch)

# 3. install the dependencies
pip install -r requirements.txt

# 4. create your settings file
copy .env.example .env
notepad .env          # fill in what you need (see sections 5 and 6)

# 5. start the server (website + API + background monitor)
python -m backend.app
```

Open **http://127.0.0.1:8000**. On first start the app:

- creates `data/stock_alerts.db` (SQLite),
- downloads the full NSE + BSE company list. If the exchanges are unreachable, it loads a starter list of the 100 NIFTY 100 companies and retries every hour,
- starts the monitor. The sidebar shows "Monitor running" with the time of the last check.

Other ways to run it:

```powershell
# same thing with uvicorn directly
uvicorn backend.app:app --host 127.0.0.1 --port 8000

# run the monitor as its own process (set RUN_MONITOR_IN_PROCESS=false in .env first)
python -m backend.workers.monitor_worker

# run the tests
python -m pytest -q
```

On Linux/macOS, use `source .venv/bin/activate` and `cp .env.example .env`.

Interactive API docs are at **http://127.0.0.1:8000/docs**.

---

## 5. Choose your price source

Pick the source in **Settings → Price data** or with `MARKET_DATA_PROVIDER` in `.env`.

### Option A: Angel One SmartAPI (recommended, free, official)

1. Open a free Angel One account if you don't have one.
2. Go to **https://smartapi.angelone.in** → sign up with your Angel One client code → **Create an app** → type **Market Feeds API**. Copy the **API key**.
3. Enable TOTP: in the Angel One app or website, under **Enable TOTP**, you get a QR code and a text **secret** (a long code of letters and digits). Copy that secret. It is not the 6-digit code.
4. In `.env`:
   ```
   MARKET_DATA_PROVIDER=auto
   ANGEL_API_KEY=your_api_key
   ANGEL_CLIENT_CODE=A123456
   ANGEL_PIN=1234
   ANGEL_TOTP_SECRET=JBSWY3DPEHPK3PXP...
   ```
5. Restart. The server logs in by itself, generating the 6-digit code from the secret, and logs in again every 6 hours or on expiry. Prices are fetched 50 symbols per request.

### Option B: NSE/BSE public website (free, no account)

Set `MARKET_DATA_PROVIDER=nse_public` (or leave `auto` without Angel keys). The server opens nseindia.com like a browser would (`curl_cffi` with a Chrome fingerprint and cookies), then reads the same JSON the website uses: quotes, all indices, market status, the whole-market "stocks traded" snapshot and historical prices. SENSEX comes from bseindia.com. After market close it also loads NSE's official end-of-day bhavcopy, labelled `END OF DAY`.

Be gentle: keep the check interval at 15 seconds or more. The client already spaces requests by at least 0.6 s and pauses itself after repeated errors (circuit breaker). This source is unofficial. If NSE changes its website, this part can break until the parser is updated.

**Check the source on your machine:** open `http://127.0.0.1:8000/api/system/diagnostics?symbol=RELIANCE` to see the raw response from each provider.

---

## 6. Set up notifications

After filling in `.env`, restart the server. Then fill in your details in **Settings** and press **Send test** next to each channel. The result shows exactly what the provider answered.

### Telegram message (free, recommended)

1. In Telegram, open **@BotFather** → `/newbot` → choose a name → copy the **token**.
2. In `.env`, set `TELEGRAM_BOT_TOKEN=123456:ABC...` and restart.
3. Open your new bot in Telegram, press **Start** and send **/id**. The bot replies with your chat ID.
4. Paste it in **Settings → Telegram chat ID** → **Save** → **Send test**.

Bot commands: `/ack` (acknowledge all), `/alerts` (list active alerts with prices), `/status`. Only your saved chat ID can use them. Alert messages have an **Acknowledge** button.

### Telegram voice call: CallMeBot (free)

1. In Telegram, send `/start` to **@CallMeBot_txtbot** once. This authorises it to call you.
2. You need a Telegram **@username** (Telegram → Settings → Username).
3. Enter it in **Settings → Telegram username for voice calls** → **Save** → **Send test**. Your Telegram app rings and a voice reads the alert.

CallMeBot is a free third-party service with no uptime guarantee and rate limits, so use it alongside the Telegram message, not instead of it. It reports `sent`, not `delivered`, because it cannot confirm that you answered.

### ntfy phone push (free)

1. Install **ntfy** from the Play Store or App Store.
2. In **Settings**, press **Generate** next to the ntfy topic → **Save**.
3. In the ntfy app, **Subscribe** to the same topic on `ntfy.sh`.
4. Alerts are sent with *urgent* priority. In the app's notification settings you can allow it to override Do Not Disturb.

Anyone who knows the topic name can read your alerts, so keep it random.

### Email (free with Gmail)

1. Turn on 2-step verification on your Google account, then create an **App Password** (Google Account → Security → App passwords).
2. In `.env`:
   ```
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_USER=you@gmail.com
   SMTP_PASSWORD=the-16-letter-app-password
   SMTP_FROM=you@gmail.com
   ```
3. Put your email in **Settings** → **Send test**.

### Loud alarm and desktop notification (free)

These work only while a PriceWatch tab is open. They use no extra service.

- Browsers block sound until you click once on the page. The sidebar shows **Click to enable alarm sound** until you do.
- Click the bell icon in the top bar to allow desktop notifications.
- The alarm loops until you press **Acknowledge**. Pick the sound and volume in Settings and press **Play** to preview.

### Phone call: Twilio (trial, then paid)

1. Sign up at twilio.com. In the trial, verify your own mobile number and get a Twilio phone number.
2. In `.env`, set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` and `TWILIO_FROM_NUMBER` (for example `+1415…`).
3. Put your mobile number in **Settings** (10-digit numbers become `+91…`).

The call speaks: *"Attention! Your RELIANCE stock has reached your target price of …"*. If you don't answer, it calls again (3 attempts, 2 minutes apart by default; change this in Settings). Limits: trial calls play a Twilio notice first and only reach verified numbers. After the trial, calls to India are paid, and Indian rules may require an Indian caller ID. Without credentials, the channel shows **skipped**. It never pretends to call.

### WhatsApp: Cloud API (official, paid per message)

1. Create a Meta developer app with WhatsApp, and get a **phone number ID** and a **permanent access token**.
2. Create and get approval for a **utility template** whose body has **5 variables**, in this order: stock, target price, current price, condition, time. Example: `Price alert: {{1}} hit your target {{2}}. Current price {{3}} ({{4}}) at {{5}}.`
3. In `.env`, set `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_TEMPLATE_NAME` and `WHATSAPP_TEMPLATE_LANG`.

Only the official API is used. Unofficial WhatsApp automation can get your number banned.

---

## 7. Test mode

You can test the whole chain without waiting for a real price move.

1. Set `MARKET_DATA_PROVIDER=simulated` in `.env` (or choose **Simulated** in Settings). A striped banner and `SIMULATED` badges appear everywhere. The market is always "open" in this mode.
2. Create an alert, for example RELIANCE above ₹1,500.
3. In **Settings → Test mode**, set RELIANCE to ₹1,502.
4. Within one check (≤ 15 s), the alarm sounds and Telegram, calls and the rest are sent. Every message starts with **[TEST - SIMULATED PRICE]**.
5. Switch back to **Server default** / `auto` when you are done.

---

## 8. Run it 24/7

Alerts only work while the server runs. Your choices:

| Option | Cost | Card needed | Notes |
|---|---|---|---|
| **Render + Neon + UptimeRobot** (below) | ₹0 | No | Easiest. Gives a link you open on your phone. The free service sleeps after 15 min without visits, so a free pinger keeps it awake. |
| Oracle Cloud "Always Free" VM | ₹0 | Yes (verification) | A real always-on Linux server. More setup. See "On an Ubuntu VM". |
| Your own PC | ₹0 | No | Must stay on and awake. Only reachable from your phone on the same Wi-Fi. |

### Free online, open from your phone (Render)

You will create three free accounts. None of them needs a card.

**1. Put the code on GitHub.** Create a new repository (for example `pricewatch`) and upload this folder. `.gitignore` already keeps `.env` and `data/` out.

**2. Create a free database on Neon** (https://neon.tech). It keeps your alerts and settings safe, because Render's free disk is wiped every time the service sleeps or restarts.
   - Sign up → **Create project** → region **AWS Asia Pacific (Singapore)**.
   - Copy the **connection string**. It looks like `postgresql://user:pass@ep-xxx.ap-southeast-1.aws.neon.tech/neondb?sslmode=require`.

**3. Deploy on Render** (https://render.com). Sign up with GitHub.
   - **New → Blueprint** → pick your `pricewatch` repository. Render reads `render.yaml` and asks for:
     - `APP_PASSWORD`: the password you will type on your phone. Make it long.
     - `DATABASE_URL`: the Neon connection string from step 2.
     - `TELEGRAM_BOT_TOKEN`, `ANGEL_*`: fill them now or later. Leave empty if you don't have them yet.
   - Press **Apply**. The first build takes about 5 minutes. Your link is `https://pricewatch-xxxx.onrender.com`.
   - To change or add secrets later: open the service → **Environment** → edit → **Save**. It redeploys by itself.

**4. Keep it awake with UptimeRobot** (https://uptimerobot.com).
   - **Add new monitor** → type **HTTP(s)** → URL `https://pricewatch-xxxx.onrender.com/api/health` → interval **5 minutes**.
   - This keeps the free service from sleeping. It also emails you if the monitor stops (`/api/health` returns 503).
   - One service running all month uses about 744 of Render's 750 free hours, so don't run a second free service on the same account.

**5. Open it on your phone.** Open the link → log in → in Chrome tap **⋮ → Add to Home screen** (Safari: **Share → Add to Home Screen**). PriceWatch now opens like an app.

The site refuses to work until `APP_PASSWORD` is set. Anyone could otherwise use it to send messages or calls through your accounts.

**Important for cloud servers:** NSE's website usually blocks requests from cloud data centres, Render included. On a cloud server:
- Use **Angel One SmartAPI** (free, official; add the `ANGEL_*` values), or
- create alerts on **BSE**, whose public prices do work from cloud servers.

### On an Ubuntu VM

```bash
sudo apt update && sudo apt install -y python3-venv git
git clone <your-repo-url> pricewatch && cd pricewatch
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env && nano .env      # set APP_PASSWORD, COOKIE_SECURE=true, your keys
```

Create `/etc/systemd/system/pricewatch.service`:

```ini
[Unit]
Description=PriceWatch stock alerts
After=network-online.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/pricewatch
ExecStart=/home/ubuntu/pricewatch/.venv/bin/uvicorn backend.app:app --host 127.0.0.1 --port 8000
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now pricewatch
sudo journalctl -u pricewatch -f      # watch the logs
```

**HTTPS with Caddy** (automatic free certificate; needs a domain or a free DuckDNS name pointing at the VM):

```bash
sudo apt install -y caddy
echo 'yourname.duckdns.org {
  reverse_proxy 127.0.0.1:8000
}' | sudo tee /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

Open ports 80 and 443 in the Oracle security list. Never expose port 8000 directly.

**Security checklist for a server:**

- `APP_PASSWORD` is set (login is rate-limited to 8 tries in 5 minutes).
- `COOKIE_SECURE=true` (HTTPS only).
- `.env` is readable only by you: `chmod 600 .env`.

**Get warned if it stops:** add a free monitor on UptimeRobot (or similar) for `https://yourname.duckdns.org/api/health`. It returns 503 when the monitor has had no heartbeat for 2 minutes.

**Separate worker (optional):** set `RUN_MONITOR_IN_PROCESS=false`, then create a second systemd unit with `ExecStart=… python -m backend.workers.monitor_worker`. The lease makes sure only one monitor is active.

**PostgreSQL (optional):** run `pip install "psycopg[binary]"` and set `DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/stock_alerts`. Tables are created automatically.

---

## 9. API reference

All endpoints return JSON. When `APP_PASSWORD` is set, every endpoint except `/api/health` and `/api/auth/*` needs the session cookie from `POST /api/auth/login`. Full interactive docs are at `/docs`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Public. `{"status":"ok","monitor_running":true}`, or 503 when the monitor is down |
| POST | `/api/auth/login` | `{"password": "..."}` → sets the session cookie |
| GET | `/api/market/overview` | Indices, market status, active provider |
| GET | `/api/market/movers?kind=gainers\|losers\|active` | Top movers from stored prices |
| GET | `/api/stocks?q=&sector=&exchange=&view=&sort=&order=&page=` | Paginated company list |
| GET | `/api/stocks/sectors` | Sectors with company counts |
| GET | `/api/stocks/search?q=reli` | Autocomplete |
| GET | `/api/stocks/{id}` | Company details plus the stored quote |
| GET | `/api/stocks/{id}/quote?exchange=NSE` | **Fresh** quote from the provider (`ok:false` and an error if unavailable) |
| GET | `/api/stocks/{id}/history?range=1M&exchange=NSE` | Chart candles (1D, 1W, 1M, 3M, 6M, 1Y, 5Y) |
| GET/POST | `/api/alerts` | List (`?status=active\|paused\|triggered`) / create |
| GET/PUT/DELETE | `/api/alerts/{id}` | Read / edit / delete |
| POST | `/api/alerts/{id}/pause` · `/resume` · `/reset` | Change state (reset = re-arm a triggered alert) |
| GET | `/api/alerts/triggers` | Trigger history |
| POST | `/api/alerts/triggers/{id}/acknowledge` · `/api/alerts/acknowledge-all` | Stop alarms, reminders and calls |
| GET/POST/DELETE | `/api/watchlist` · `/api/watchlist/{stock_id}` | Watchlist |
| GET | `/api/notifications?channel=&status=&kind=&page=` | Notification history |
| GET | `/api/notifications/channels` | Which channels are ready, and what each one is missing |
| GET/PUT | `/api/settings` | Your settings (secrets are never returned, only true/false) |
| POST | `/api/settings/test/{channel}` | Send a real test: `telegram`, `callmebot_call`, `ntfy`, `email`, `twilio_call`, `whatsapp`, `browser`, `sound` |
| GET | `/api/system/status` | Monitor, provider, company list, snapshot and integrations |
| POST | `/api/system/sync-universe` · `/api/system/refresh-snapshot` | Maintenance |
| POST | `/api/system/simulate-price` | Test mode only: `{"stock_id":1,"price":1502}` |
| GET | `/api/system/diagnostics?symbol=RELIANCE` | Raw provider response, for debugging |
| GET | `/api/events/stream` | Server-Sent Events: `alert_triggered`, `alert_acknowledged`, `monitor_cycle`, `quotes`, … |

Example: create an alert with curl (no password set):

```bash
curl -X POST http://127.0.0.1:8000/api/alerts -H "Content-Type: application/json" \
  -d '{"stock_id": 1, "condition": "above", "target_price": 1500, "channels": ["telegram", "sound"]}'
```

---

## 10. Troubleshooting

| Problem | What to check |
|---|---|
| "Monitor not responding" in the sidebar | Is the server process still running? Look at `data/app.log`. With `RUN_MONITOR_IN_PROCESS=false` you must start the worker separately. |
| Only ~100 companies are listed | The NSE/BSE list download failed (shown on the All companies page with the error). Check your internet, then press **Re-sync company list** in Settings. |
| Prices show `STALE` or "Market data unavailable" | The source is failing. Settings → System shows whether NSE requests are paused after errors. Try `/api/system/diagnostics?symbol=RELIANCE`. Consider Angel One. |
| NSE answers 401/403 | NSE's bot protection blocked the request. The client re-opens the homepage for fresh cookies and retries, then backs off for 30 s to 10 min. Some cloud/datacenter IPs are blocked by NSE: use Angel One on servers. |
| Angel One "Invalid totp" | `ANGEL_TOTP_SECRET` must be the base32 secret, not the 6-digit code. Also check that the server clock is correct (`timedatectl`). |
| Telegram test says `failed: chat not found` | Press **Start** in your bot first, then copy the chat ID from `/id` again. |
| CallMeBot test fails | Send `/start` to @CallMeBot_txtbot, and use your Telegram @username (not the phone number) if you have one. |
| No sound | Click anywhere on the page once (browser autoplay rule). Check the volume in Settings and that the tab isn't muted. |
| Desktop notifications don't appear | Click the bell icon in the top bar and allow them. Check Windows Focus Assist / Do Not Disturb. |
| Email fails with "Username and Password not accepted" | Use a Gmail **App Password**, not your normal password. |
| An alert fired immediately | The price was already past the target when you saved it. The form warns about this. |
| `Activate.ps1 cannot be loaded` | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| Port 8000 already in use | Set `PORT=8001` in `.env`. |

Logs go to the console and to `data/app.log` (rotated at 5 MB, 3 old files kept).

---

## 11. Project structure

```
indian-stock-alert/
├── backend/
│   ├── app.py                 FastAPI app: security headers, routers, static files, starts the monitor
│   ├── config.py              every setting and secret, read from .env
│   ├── database.py            SQLAlchemy engine/session (SQLite WAL, PostgreSQL-ready)
│   ├── security.py            password login, signed session cookie, rate limit
│   ├── schemas.py             request validation (Pydantic)
│   ├── models/__init__.py     tables: stocks, quotes, alerts, alert_triggers, notification_history, …
│   ├── routes/                REST API: market, stocks, alerts, user (watchlist/notifications/settings), system
│   ├── services/
│   │   ├── market_data/       providers: nse_public.py, angelone.py, simulated.py, plus http_client, market_hours
│   │   ├── quote_service.py   one front door for prices: fallback, caching, labelling, saving
│   │   ├── universe.py        downloads and merges the NSE + BSE company lists, maps sectors
│   │   ├── alert_engine.py    pure condition logic (tested)
│   │   ├── stock_monitor.py   the background loop
│   │   ├── notification_service.py  dispatch, retries, reminders, acknowledgement
│   │   ├── channels.py        one function per provider (Telegram, CallMeBot, Twilio, SMTP, ntfy, WhatsApp)
│   │   └── telegram_listener.py     bot commands and the Acknowledge button
│   ├── workers/monitor_worker.py    run the monitor as a separate process
│   └── data/seed_stocks.csv   starter list (NIFTY 100) used only when the exchanges are unreachable
├── frontend/
│   ├── index.html, companies.html, search.html, watchlist.html, alerts.html,
│   │   notifications.html, settings.html, login.html
│   ├── css/                   style.css (tokens, components), dashboard.css (pages), responsive.css
│   ├── js/common.js           API wrapper, formatters, layout, SSE, alarm popup
│   ├── js/sound.js            Web Audio alarm sounds (no audio files needed)
│   ├── js/<page>.js           one script per page
│   └── assets/vendor/         Chart.js, Lucide, fonts (served locally, no CDN)
├── tests/                     pytest: alert logic, parsers, full API flow
├── data/                      created at runtime: database, logs, caches (git-ignored)
├── requirements.txt
└── .env.example
```

---

## 12. Limits you should know about

- **The NSE/BSE website source is unofficial.** It reads the JSON behind nseindia.com and bseindia.com. NSE's terms of use restrict automated access, and NSE can change or block it at any time. Use it for personal, low-frequency monitoring only. Angel One SmartAPI is the reliable free option.
- **"Live" means polled.** Prices are checked every 15 s by default (configurable down to 5 s). A spike that reverses within a few seconds can be missed. "Reaches exactly" also fires if the price jumps over the target between two checks.
- **Market cap** comes from the exchange (Angel One / NSE issued shares × price) and can be missing for some companies.
- **The 1-day chart on the free NSE source** is built from prices this server recorded, so it covers only stocks on your watchlist or alerts, from the moment they were added.
- **Browser sound and desktop notifications** need an open tab. For alerts while you are away, use Telegram, the Telegram voice call, ntfy, email or a phone call.
- **CallMeBot** is a free third-party service. Don't rely on it alone.
- This tool is for information only. It is not investment advice and places no orders.
