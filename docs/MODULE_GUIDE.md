# Feature Module Development Guide (Vertical Slices)

Sahbna Bot uses automatic module discovery ([app/core/loader.py](../app/core/loader.py)). You can add a new feature without editing `app/main.py` or any other existing module.

## 1. Folder Structure

Create a self-contained directory under `app/modules/<feature_name>/`:

```text
app/modules/<feature_name>/
├── __init__.py       # Optional exports
├── router.py         # REQUIRED: defines `router = Router(name="<feature_name>")`
├── service.py        # Business logic & external API calls (keep router thin)
└── schemas.py        # Optional Pydantic models / DTOs specific to this feature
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
