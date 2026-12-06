# Feature Module Development Guide (Vertical Slices)

Sahbna Bot uses automatic module discovery ([app/core/loader.py](../app/core/loader.py)). You can add a new feature without editing `app/main.py` or any other existing module.

## 1. Folder Structure (Vertical Slice + Clean Architecture)

For simple slices (e.g. `system`), a single `router.py` is enough. For feature-rich slices (e.g. `youtube`, `ai`, `scheduler`), use **Clean Architecture** inside the vertical slice:

```text
app/modules/<feature_name>/
├── __init__.py          # Exports `router`
├── router.py            # REQUIRED: Composition root wiring adapters -> use cases -> handlers
├── domain/              # Pure Python entities, domain errors, and Protocol ports (zero framework imports)
├── application/         # Use cases orchestrating domain ports
├── infrastructure/      # External adapters (APIs, yt-dlp, DB, caches, converters)
└── presentation/        # Thin Telegram filters, keyboards, and handlers
```

## 2. Minimal `router.py` Template

```python
"""<Feature> module handlers."""

from __future__ import annotations

import html
import logging

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.core.config import Settings

logger = logging.getLogger(__name__)
router = Router(name="example")


@router.message(Command("example"))
async def handle_example(message: Message, settings: Settings) -> None:
    """Example handler demonstrating DI and safe HTML escaping."""
    user = html.escape(message.from_user.first_name if message.from_user else "user")
    await message.answer(f"Hello <b>{user}</b> from example module ({settings.env}).")
```

## 3. Rules & Best Practices

- **Keep `router.py` thin:** Parse inputs, call `service.py`, format the Telegram reply.
- **Inject shared dependencies by name:** `settings: Settings` and `started_at: float` are automatically injected by `aiogram` from `Dispatcher` workflow data.
- **Escape dynamic text:** The bot uses `ParseMode.HTML` by default—always wrap user-supplied strings with `html.escape(...)`.
- **Let unhandled errors bubble up:** `ErrorHandlerMiddleware` catches unexpected exceptions globally, logs full context + traceback, and notifies the user safely. Only catch expected domain errors locally to show helpful messages.
- **Avoid cross-module imports:** Keep modules isolated. Shared utilities belong in `app/core/`.
- **Add unit tests:** Add tests under `tests/test_<feature>.py` and run:
  ```powershell
  .\.venv\Scripts\python.exe -m unittest discover -s tests -v
  ```
- **Update context doc:** Add the new module to the table in [docs/PROJECT_CONTEXT.md](PROJECT_CONTEXT.md) once implemented.
