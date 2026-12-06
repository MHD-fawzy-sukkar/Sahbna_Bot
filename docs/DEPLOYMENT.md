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

## 2. Deploying to Hugging Face Spaces (Free Docker Hosting)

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

---

## 3. Deploying to Render

1. Create a **New Web Service** connected to `MHD-fawzy-sukkar/Sahbna_Bot`.
2. Runtime: **Docker** (auto-detects `Dockerfile`).
3. Environment Variables:
   - `BOT_TOKEN` = your bot token
   - `ENV` = `production`
   - (`PORT` is automatically provided by Render and read by `app/core/config.py`.)
4. Health Check Path: `/health`.
