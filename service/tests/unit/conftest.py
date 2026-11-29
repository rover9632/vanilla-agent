"""Shared fixtures for the API test modules (helpers live in :mod:`http_app`).

Only what pytest must discover lives here: a booted app, a provider factory, and
logged-in sessions with their own cookie jars. Module-level fixtures in
``test_main_app``/``test_auth_api`` still override these where they define their own,
so nothing that predates T5.2b changes behaviour.

Each test gets a fresh app on a fresh database: runs, sessions and rate-limit buckets
are per-process state, and a shared one would make an ordering accident look like a
pass.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from http_app import (
    ProviderFactory,
    Session,
    boot,
    close_live_streams,
    open_client,
    sign_in,
    test_env,
)


@pytest.fixture
def provider() -> ProviderFactory:
    return ProviderFactory()


@pytest.fixture
def env(tmp_path: Path) -> Any:
    return test_env(tmp_path)


@pytest.fixture
async def booted(
    env: Any, provider: ProviderFactory
) -> AsyncIterator[tuple[FastAPI, Any]]:
    """``(app, runtime)`` with its collaborators closed on the way out."""
    app, runtime = await boot(env, provider)
    try:
        yield app, runtime
    finally:
        # Hang up any stream a failed test left open first: an unconsumed streaming
        # response keeps its ASGI call awaiting a disconnect that never comes, and
        # anything closed underneath it then waits on a request that cannot finish.
        await close_live_streams()
        await runtime.assembler.settle()
        await runtime.events.close()
        await runtime.clients.aclose()
        await runtime.db.close()


@pytest.fixture
async def client(booted: tuple[FastAPI, Any]) -> AsyncIterator[httpx.AsyncClient]:
    app, _ = booted
    async with open_client(app) as http:
        yield http


@pytest.fixture
async def user(client: httpx.AsyncClient) -> Session:
    return await sign_in(client, "ada@example.test")


@pytest.fixture
async def other_user(booted: tuple[FastAPI, Any]) -> AsyncIterator[Session]:
    """A second identity on its own cookie jar (see :func:`http_app.open_client`)."""
    app, _ = booted
    async with open_client(app) as http:
        yield await sign_in(http, "bob@example.test")


@pytest.fixture
async def anonymous(booted: tuple[FastAPI, Any]) -> AsyncIterator[httpx.AsyncClient]:
    """A client that has never logged in — the only way to test the session gate."""
    app, _ = booted
    async with open_client(app) as http:
        yield http
