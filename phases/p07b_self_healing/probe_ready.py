"""When is the probe app really serving? An HTTP answer, not an accepted TCP connection.

Prod run fc377ca1: with the Docker sandbox the app's port is published by docker-proxy, which accepts a TCP
connection on the host port at once, before uvicorn inside the container listens. The probe's readiness check was a
socket connect, so it declared the app ready immediately; the startup GET /health then got "Server disconnected
without sending a response" (36 ms), the probe ended, and its cleanup stopped the container - which is the
"Uvicorn running ... Shutting down" 0.2 s apart in quality_probe.log. Ready now means the app answered HTTP (any
status: the startup layer judges the code), and an app that exits while starting is reported as such at once.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

# get(url) -> HTTP status; raises while nothing answers
Getter = Callable[[str], Awaitable[int]]


async def httpx_get(url: str) -> int:
    import httpx
    async with httpx.AsyncClient(timeout=2.0, follow_redirects=False) as client:
        return (await client.get(url)).status_code


async def wait_until_serving(base_url: str, proc: Any, *, timeout_s: float = 20.0, interval_s: float = 0.5,
                             get: Optional[Getter] = None) -> Optional[str]:
    """None once GET /health answered with any HTTP status; else why the app is not serving."""
    get = get or httpx_get
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    last = "no answer yet"
    while loop.time() < deadline:
        code = await asyncio.to_thread(proc.poll) if proc is not None else None
        if code is not None:
            return f"the app exited while starting (exit code {code})"
        try:
            status = await get(f"{base_url}/health")
            logger.debug("[p07b quality_probe] app answered HTTP %s", status)
            return None
        except Exception as exc:   # connection refused / reset / disconnected: not serving yet
            last = f"{type(exc).__name__}: {exc}"
        await asyncio.sleep(interval_s)
    return f"the app did not answer HTTP within {int(timeout_s)}s ({last})"
