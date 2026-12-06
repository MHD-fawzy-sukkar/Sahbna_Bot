"""Plug-and-play vertical slice router discovery for feature modules."""

from __future__ import annotations

import importlib
import logging
import pkgutil
from types import ModuleType

from aiogram import Dispatcher, Router
from aiogram.types import BotCommand

logger = logging.getLogger(__name__)


def discover_and_register_modules(
    dp: Dispatcher,
    modules_package: str = "app.modules",
) -> list[str]:
    """Discover all feature packages under `app.modules` and register their routers.

    Any subpackage `app/modules/<feature>/` containing a `router.py` that exposes
    an `aiogram.Router` named `router` is automatically registered without editing
    existing core files.
    """
    package: ModuleType = importlib.import_module(modules_package)
    package_path = getattr(package, "__path__", None)
    if package_path is None:
        return []

    loaded_modules: list[str] = []
    subpackages = sorted(
        (info.name for info in pkgutil.iter_modules(package_path) if info.ispkg)
    )

    for feature_name in subpackages:
        router_module_path = f"{modules_package}.{feature_name}.router"
        try:
            router_module = importlib.import_module(router_module_path)
        except ModuleNotFoundError as exc:
            # Skip subpackages that intentionally do not define a router.py,
            # while re-raising missing internal imports inside router.py.
            if exc.name == router_module_path:
                logger.warning(
                    "Skipping feature package without router.py",
                    extra={"feature": feature_name},
                )
                continue
            raise

        router = getattr(router_module, "router", None)
        if not isinstance(router, Router):
            logger.warning(
                "Skipping feature router.py without a valid aiogram Router",
                extra={"feature": feature_name, "module": router_module_path},
            )
            continue

        dp.include_router(router)
        loaded_modules.append(feature_name)
        logger.info(
            "Registered feature module",
            extra={"feature": feature_name, "router": router.name},
        )

    return loaded_modules


def collect_module_commands(modules_package: str = "app.modules") -> list[BotCommand]:
    """Collect optional `COMMANDS: list[BotCommand]` declared by each feature module."""
    package: ModuleType = importlib.import_module(modules_package)
    package_path = getattr(package, "__path__", None)
    if package_path is None:
        return []

    commands: list[BotCommand] = []
    seen: set[str] = set()
    subpackages = sorted(
        (info.name for info in pkgutil.iter_modules(package_path) if info.ispkg)
    )

    for feature_name in subpackages:
        router_module_path = f"{modules_package}.{feature_name}.router"
        try:
            router_module = importlib.import_module(router_module_path)
        except ModuleNotFoundError as exc:
            if exc.name == router_module_path:
                continue
            raise

        raw_commands = getattr(router_module, "COMMANDS", None)
        if not isinstance(raw_commands, list):
            continue

        for cmd in raw_commands:
            if isinstance(cmd, BotCommand) and cmd.command not in seen:
                commands.append(cmd)
                seen.add(cmd.command)

    return commands
