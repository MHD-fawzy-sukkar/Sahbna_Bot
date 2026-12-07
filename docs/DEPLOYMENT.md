# Deployment & Testing Guide

## 1. Local Testing

1. Ensure `.env` exists in the project root (never commit it):
   ```env
   BOT_TOKEN=<your_bot_token>
   PORT=7860
   ENV=development
   LOG_LEVEL=INFO
   ```
2. Run the bot:
   ```powershell
   .\.venv\Scripts\python.exe -m app.main
   ```
3. Verify:
   - **Health check:** Open `http://127.0.0.1:7860/health` — expect `200 OK` JSON (`{"status": "ok", ...}`).
   - **Telegram:** Open your bot in Telegram and send `/start` and `/ping`.
4. Stop cleanly with `Ctrl+C` (triggers graceful shutdown for both polling and `aiohttp`).

> **Important:** Stop the local bot before running it on Hugging Face Spaces or Render. Running two polling instances with the same `BOT_TOKEN` causes Telegram `TelegramConflictError`.

---

## 2. Production Deployment

### YouTube cookies on Railway

Open the `Sahbna_Bot` service under `production`, go to **Variables**, and add
`YT_COOKIES_TXT` with the full, multiline contents of the Netscape `cookies.txt`
file. Seal the variable, then deploy the change. The bot stages the secret in a
private temporary file. An explicit `YT_COOKIES_PATH` takes precedence.

### Render deployment reference

The suspended Render service used the following configuration:
- **Live URL:** `https://sahbna-bot.onrender.com`
- **Health Endpoint:** `https://sahbna-bot.onrender.com/health` (`200 OK` JSON)
- **Auto-Deploy:** Connected directly to `MHD-fawzy-sukkar/Sahbna_Bot` (`main` branch). Every `git push origin main` automatically rebuilds the `Dockerfile` and redeploys.
- **Keep-Alive:** Configured on `cron-job.org` to send a `GET` ping every 10 minutes so the Free tier does not spin down after 15 minutes of inactivity.

### Render Configuration Reference

- **Runtime:** Docker (auto-detects `Dockerfile`)
- **Environment Variables:**
  - `BOT_TOKEN` = Telegram bot token
  - `ENV` = `production`
  - (`PORT` is automatically injected by Render and read by `app/core/config.py`.)
- **Health Check Path:** `/health`

### YouTube audio

- Compare `queue_ms`, `probe_ms`, `download_ms`, and `convert_ms` in the
  `YouTube audio downloaded` log. The `Telegram audio delivered` log reports
  `click_to_send_ms`, `upload_ms` for fresh uploads, and whether a Telegram file ID was reused.
- Repeated requests reuse Telegram's file ID. To keep these IDs across restarts,
  set `YT_FILE_ID_CACHE_PATH` to a writable file on an existing persistent disk,
  for example `/var/data/youtube-audio.sqlite3`. Use a separate database for each bot token.
  Without a persistent disk, the cache starts empty after a restart.
- If yt-dlp logs `bot_blocked: true`, YouTube requested verification before the
  audio could be uploaded. Check the existing `/etc/secrets/cookies.txt` secret
  and whether it is still accepted by YouTube.

---

## 3. Optional Alternative — Hugging Face Spaces (Requires PRO for Docker SDK)

This repository is pre-configured for Hugging Face Spaces:
- `README.md` includes the required Hugging Face YAML metadata (`sdk: docker`, `app_port: 7860`).
- `Dockerfile` runs as non-root UID `1000`, exposes port `7860`, and serves `GET /health`.
- `.github/workflows/deploy-hf.yml` automatically syncs `main` to Hugging Face Spaces once configured.

### Setup Steps

1. **Create a Space on Hugging Face:**
   - Go to https://huggingface.co/new-space
   - Choose a Space name (e.g., `sahbna-bot`), select **Docker** (Blank template), **Free CPU basic**, and set visibility (**Public** or **Private**).
2. **Add `BOT_TOKEN` as a Space Secret (Never in Code):**
   - Open your Space -> **Settings** -> **Variables and secrets** -> **New secret**.
   - Name: `BOT_TOKEN`
   - Value: your Telegram bot token.
   - *(Optional)* Add a Variable `ENV` = `production` (already defaulted in `Dockerfile`).
3. **Connect Auto-Deploy from GitHub (Recommended):**
   - Generate a Hugging Face Access Token with **Write** permission at https://huggingface.co/settings/tokens
   - In GitHub (`Sahbna_Bot`) -> **Settings** -> **Secrets and variables** -> **Actions** -> **New repository secret**:
     - `HF_TOKEN`: your Hugging Face `hf_...` write token
     - `HF_SPACE_REPO`: `<your-hf-username>/<your-space-name>` (e.g. `mhdfawzy/sahbna-bot`)
   - Every push to `main` (or manual run in GitHub **Actions**) automatically builds & deploys your Space.
4. **Alternative — Manual Direct Push to Hugging Face:**
   ```bash
   git remote add hf https://huggingface.co/spaces/<username>/<space-name>
   git push hf main --force
   ```

### Verifying the Deployed Bot on Hugging Face Spaces

1. Watch the **Logs** tab in your Space until you see:
   - `Health server started` (port `7860`)
   - `Starting Telegram bot polling`
2. Visit `https://<username>-<space-name>.hf.space/health` -> should return `200 OK` JSON.
3. Open your bot in Telegram and send `/start` and `/ping` -> uptime and `production` environment confirm live deployment.

> **Note on Free HF Spaces Sleep:** Free CPU Spaces sleep after ~48 hours of zero HTTP traffic. You can keep it awake with a free external uptime monitor (e.g., UptimeRobot or cron-job.org) pinging `https://<username>-<space-name>.hf.space/health` every 15–30 minutes.
