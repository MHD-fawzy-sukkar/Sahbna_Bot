---
title: Sahbna Bot
emoji: 🤖
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# Sahbna Bot (`aiogram 3.x`)

Modular, production-ready Telegram bot built with **Python 3.11+**, **aiogram 3.x**, **aiohttp**, and **pydantic-settings**.

## Documentation

- [Project Context (Architecture & Quick Reference)](docs/PROJECT_CONTEXT.md)
- [Feature Module Development Guide](docs/MODULE_GUIDE.md)
- [Deployment & Testing Guide (Hugging Face Spaces / Render / Local)](docs/DEPLOYMENT.md)

## Music search

Send `يوت <song title>` to search YouTube, or `يوت <YouTube video link>`
to use a specific video. Send `بحث أنت عمري ساعة`, `بحث الهوى سلطان جورج وسوف`,
or `بحث حبيب القلب محمد عبد الوهاب` to search Internet Archive. If the curated indexes have no
match, the bot searches Internet Archive's live audio catalog and checks the returned
items for public MP3 files matching the title or artist. Coverage depends on the
metadata supplied by Archive contributors.

Archive results show the recording duration when available. The bot asks Telegram
to fetch eligible MP3s directly and uploads the same file if Telegram rejects the URL.
Recordings that exceed the upload limit open on Internet Archive.

The Arabic classics index records the precise archive file, artist, and duration
for each version, including the [60:30 Morocco recording of Enta Omri](https://archive.org/details/EntaOmri-tessgilette-zemene).
The CompMusic index includes playable-size MP3s from the [Arab-Andalusian music corpus](https://zenodo.org/records/1291776)
by Chaachoo, Sordo, Pretto, Caro Repetto, Bozkurt and Serra. Audio comes from their
[CompMusic Internet Archive collection](https://archive.org/details/arabandalusian)
under CC BY-NC 4.0. The catalog adds Arabic search aliases and shortens artist
prefixes in display titles. Each audio message includes attribution and the
dataset link.

On Render, set the service's `DATABASE_URL` to a PostgreSQL connection string for
persistent Telegram file IDs. The bot creates `audio_cache (video_id, file_id, title)`
on startup. The database role needs permission to create the table. After a successful
send, a later request for the same video can resend its Telegram file ID across
deploys without starting yt-dlp. The existing local cache handles requests when
PostgreSQL is unavailable or unconfigured.

Filter Render logs by `video_id` to inspect a request. `download_sec` measures
yt-dlp extraction and audio transfer together, `upload_sec` measures the Telegram
send call, and `file_size_mb` shows the size in decimal megabytes. The provider
also logs `queue_ms`, `probe_ms`, `download_ms`, and `convert_ms`. A cache hit
reports `cached=true` and `download_sec=0.0`.

## Architecture (Feature-Based / Vertical Slice)

```text
app/
├── core/
│   ├── config.py        # Pydantic-settings validation (fails fast if BOT_TOKEN is missing)
│   ├── health.py        # Concurrent aiohttp health server (GET /health -> 200 OK JSON)
│   ├── loader.py        # Auto-discovers & registers isolated feature routers
│   └── logger.py        # Structured logging (JSON in production, readable text in dev)
├── middlewares/
│   └── error_handler.py # Global error boundary catching unhandled exceptions cleanly
├── modules/
│   └── system/          # Isolated vertical slice (/start, /ping)
│       └── router.py
└── main.py              # Wires Bot, Dispatcher, health server, and SIGINT/SIGTERM shutdown
```

### Adding a New Feature Module (Zero Core Changes)

Create `app/modules/<feature>/router.py` exposing `router = Router(name="<feature>")`. It is automatically discovered and registered at startup. See [docs/MODULE_GUIDE.md](docs/MODULE_GUIDE.md).

## Quick Start

```bash
cp .env.example .env
# Add your BOT_TOKEN to .env
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS:        source .venv/bin/activate
pip install -r requirements.txt
python -m app.main
```

Health endpoint: `GET http://127.0.0.1:7860/health`
