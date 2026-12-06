# Sahbna Bot — Project Context (Agent & Developer Quick Reference)

> **Read this file first** at the start of any session to understand the entire codebase, architecture contracts, and conventions without scanning every file.

## 1. Overview & Tech Stack

- **Purpose:** Scalable, modular Telegram bot built with a strict **Feature-Based (Vertical Slice)** architecture.
- **Runtime:** Python `3.11+`
- **Framework:** `aiogram 3.x` (long polling + `HTML` default parse mode)
- **Health Server:** `aiohttp` (`GET /health` and `GET /` on `0.0.0.0:$PORT`, default `7860`)
- **Config:** `pydantic-settings` (strict validation, `SecretStr` for tokens, fails fast on startup)
- **Bot Identity:** `@Sahbna_bot` (`Sahbna`)
- **Production Hosting:** Render (Free Docker Web Service, auto-deploy on `main` push)
- **Live URL & Health Check:** `https://sahbna-bot.onrender.com/health` (kept awake via `cron-job.org` every 10 min)
- **GitHub Remote:** `https://github.com/MHD-fawzy-sukkar/Sahbna_Bot.git` (`main` branch)

## 2. File Map & Responsibilities

| Path | Responsibility |
| --- | --- |
| `app/main.py` | Entry point. Loads settings, initializes logging, creates `Bot` & `Dispatcher`, attaches global `ErrorHandlerMiddleware`, auto-registers modules, runs polling + `HealthServer` concurrently via `asyncio.gather`, handles `SIGINT`/`SIGTERM`. |
| `app/core/config.py` | `Settings(BaseSettings)` & `load_settings()`. Validates `BOT_TOKEN` (required, non-empty `SecretStr`), `PORT` (`1..65535`, default `7860`), `ENV` (`development\|staging\|production`), `LOG_LEVEL`. |
| `app/core/logger.py` | `setup_logging()` with `JsonFormatter` (prod) and `StructuredTextFormatter` (dev). |
| `app/core/health.py` | `HealthServer` running `aiohttp.web` with `GET /health` -> `200 OK` JSON (`status`, `env`, `uptime_seconds`, `timestamp`). |
| `app/core/loader.py` | `discover_and_register_modules(dp)` — scans `app/modules/*/router.py` alphabetically and calls `dp.include_router(router)`. |
| `app/middlewares/error_handler.py` | `ErrorHandlerMiddleware` registered on `dp.update.outer_middleware`. Catches unhandled exceptions, logs structured context, sends generic user fallback notice, re-raises `asyncio.CancelledError`. |
| `app/modules/system/router.py` | First isolated vertical slice: `/start` and `/ping` (reports status, uptime, env). |
| `app/modules/youtube/` | Clean Architecture vertical slice (`domain/`, `application/`, `infrastructure/`, `presentation/`, `router.py` composition root): Arabic `"يوت"` / `"يوت <query>"` top-3 inline search + single-pass HTTPS native `.m4a` download (<49 MB, skip HLS, IPv4, 10MB chunks, `DENO_V8_FLAGS` 128MB cap, Telegram `file_id` LRU cache, guaranteed `/tmp` cleanup). |
| `Dockerfile` | `python:3.11-slim`, non-root `appuser` (UID `1000`), port `7860`, stdlib `HEALTHCHECK`, exec-form `CMD ["python", "-m", "app.main"]`. |
| `.github/workflows/deploy-hf.yml` | Auto-syncs `main` to Hugging Face Spaces when `HF_TOKEN` & `HF_SPACE_REPO` secrets are configured. |
| `tests/test_foundation.py` | Automated `unittest` suite covering config, logging, live health server, error boundary (unit + end-to-end `dp.feed_update`), module auto-discovery, and `/start` + `/ping`. |

## 3. Architectural Contracts (Do Not Break)

1. **Zero-Touch Core for New Features:** Every new feature (AI, Music, Scheduler, etc.) lives in its own package `app/modules/<feature>/` exposing `router: aiogram.Router` inside `router.py`. Never hardcode feature imports in `app/main.py`.
2. **Dependency Injection via Dispatcher Workflow Data:** Shared read-only dependencies (`settings: Settings`, `started_at: float`, and future clients/pools) are registered on `Dispatcher(...)` in `app/main.py` and injected into handlers by parameter name.
3. **Global Error Isolation:** Never remove `ErrorHandlerMiddleware` from `dp.update.outer_middleware`, and never catch/swallow `asyncio.CancelledError`.
4. **No Blocking Calls:** All I/O inside handlers/services must be async (or offloaded via `asyncio.to_thread`).
5. **Strict Secret Hygiene:** `.env` is gitignored and dockerignored. Never commit secrets, tokens, or `.env` files. Always keep `BOT_TOKEN` as `SecretStr`.
6. **Single Poller Rule:** Telegram allows only **one** active `getUpdates` poller per bot token at a time. Stop the local bot before testing the deployed instance (and vice versa) to avoid `TelegramConflictError`.

## 4. Current Modules & Roadmap

| Module | Path | Status | Commands / Features |
| --- | --- | --- | --- |
| `system` | `app/modules/system/` | Implemented | `/start`, `/ping`, `/help` (auto-registered in Telegram `/` menu) |
| `youtube` | `app/modules/youtube/` | Implemented | `"يوت"` -> `"يوت شو !"`; `"يوت <query>"` (top-3 inline search + fast zero-transcode `.m4a` <49MB, no duration cap, `file_id` cache) |
| `ai` | `app/modules/ai/` | Planned | — |
| `scheduler` | `app/modules/scheduler/` | Planned | — |

## 5. Quick Commands

```powershell
# Run automated test suite
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# Run bot locally (requires .env with BOT_TOKEN)
.\.venv\Scripts\python.exe -m app.main

# Check health endpoint locally
curl http://127.0.0.1:7860/health
```

## 6. Related Docs

- [docs/MODULE_GUIDE.md](MODULE_GUIDE.md) — How to create a new vertical slice module.
- [docs/DEPLOYMENT.md](DEPLOYMENT.md) — GitHub, Hugging Face Spaces, and Render deployment guide.
