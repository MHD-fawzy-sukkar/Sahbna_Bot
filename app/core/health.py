"""Lightweight aiohttp health check server for container and PaaS liveness probes."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timezone

from aiohttp import web

logger = logging.getLogger(__name__)


class HealthServer:
    """Runs an HTTP health endpoint concurrently alongside the Telegram bot."""

    def __init__(
        self,
        port: int,
        env: str,
        started_at: float | None = None,
        host: str = "0.0.0.0",
    ) -> None:
        self._host = host
        self._port = port
        self._env = env
        self._revision = os.getenv("RAILWAY_GIT_COMMIT_SHA")
        self._started_at = started_at if started_at is not None else time.monotonic()
        self._runner: web.AppRunner | None = None

    def create_app(self) -> web.Application:
        """Build the aiohttp web application with health routes."""
        app = web.Application()
        app.router.add_get("/health", self._handle_health)
        app.router.add_get("/", self._handle_health)
        return app

    async def _handle_health(self, _request: web.Request) -> web.Response:
        uptime_seconds = round(max(0.0, time.monotonic() - self._started_at), 2)
        payload = {
            "status": "ok",
            "env": self._env,
            "uptime_seconds": uptime_seconds,
            "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        }
        if self._revision:
            payload["revision"] = self._revision
        return web.json_response(payload, status=200)

    async def start(self) -> None:
        """Bind and start the HTTP server."""
        app = self.create_app()
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, host=self._host, port=self._port)
        await site.start()
        logger.info(
            "Health server started",
            extra={"host": self._host, "port": self._port, "endpoint": "/health"},
        )

    async def stop(self) -> None:
        """Gracefully shut down the HTTP server."""
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            logger.info("Health server stopped")

    async def serve(self, stop_event: asyncio.Event) -> None:
        """Start the server and keep it running until `stop_event` is set."""
        await self.start()
        try:
            await stop_event.wait()
        finally:
            await self.stop()
