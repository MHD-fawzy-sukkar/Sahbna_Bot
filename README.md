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
