"""Shared test helpers. No test here talks to a real API."""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db  # noqa: E402


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    """A fresh SQLite file per test."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    db.init_db()
    return db


@asynccontextmanager
async def fake_server(routes: dict):
    """Run a local HTTP server. routes: {"/path": async handler(request) -> web.Response}.

    Every request is recorded in `server.requests` as (path, headers, json body).
    """
    app = web.Application()
    requests: list[tuple[str, dict, dict]] = []

    def wrap(handler):
        async def inner(request: web.Request) -> web.StreamResponse:
            requests.append((request.path, dict(request.headers), await request.json()))
            return await handler(request)
        return inner

    for path, handler in routes.items():
        app.router.add_post(path, wrap(handler))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

    class Server:
        requests: list[tuple[str, dict, dict]]
        url: str = f"http://127.0.0.1:{port}"

    Server.requests = requests
    try:
        yield Server
    finally:
        await runner.cleanup()
