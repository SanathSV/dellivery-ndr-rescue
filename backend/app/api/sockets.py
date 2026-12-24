"""WebSocket plumbing shared by the chat page and the console (CH-01, PHASE_04 D2, D3).

    browser ──connect──► origin check (CORS_ORIGINS; a script with no Origin header is allowed)
            ──1st frame {"type": "auth", ...} within 5 s──► token check, else closed (4401)
            ◄── notices pushed by the hub, coalesced; the handler reads the data itself

The token is in the first frame, never the URL (URLs end up in access logs). A notice only says
what changed, so a dropped one costs nothing: the next notice or a reconnect catches up.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

AUTH_TIMEOUT_S = 5.0
CLOSE_POLICY = 1008  # an origin we don't serve
CLOSE_AUTH = 4401  # no valid token in the first frame


async def accept(ws: WebSocket, origins: tuple[str, ...]) -> dict[str, Any] | None:
    """Accept the socket and read its auth frame. None (and the socket closed) when it fails."""
    origin = ws.headers.get("origin")
    if origin is not None and origin.rstrip("/") not in origins:
        await ws.close(code=CLOSE_POLICY)
        return None
    await ws.accept()
    try:
        first = await asyncio.wait_for(ws.receive_json(), AUTH_TIMEOUT_S)
    except (TimeoutError, WebSocketDisconnect, ValueError, KeyError, RuntimeError):
        first = None
    if not isinstance(first, dict) or first.get("type") != "auth":
        await close(ws, CLOSE_AUTH)
        return None
    return first


async def close(ws: WebSocket, code: int) -> None:
    with contextlib.suppress(Exception):
        await ws.close(code=code)


async def pump(ws: WebSocket, q: asyncio.Queue[dict[str, Any]],
               handle: Callable[[list[dict[str, Any]]], Awaitable[None]]) -> None:
    """Until the client leaves: wait for hub notices (answering the client's "ping" frames meanwhile),
    take everything that queued up at once, and let `handle` send what changed."""
    recv: asyncio.Task[str] = asyncio.create_task(ws.receive_text())
    try:
        while True:
            getter: asyncio.Task[dict[str, Any]] = asyncio.create_task(q.get())
            done, _ = await asyncio.wait({recv, getter}, return_when=asyncio.FIRST_COMPLETED)
            if recv in done:
                getter.cancel()
                try:
                    frame = recv.result()
                except (WebSocketDisconnect, RuntimeError):
                    return
                if "ping" in frame:
                    await ws.send_json({"type": "pong"})
                recv = asyncio.create_task(ws.receive_text())
                continue
            notices = [getter.result()]
            while not q.empty():
                notices.append(q.get_nowait())
            await handle(notices)
    except (WebSocketDisconnect, RuntimeError):
        return
    finally:
        recv.cancel()
