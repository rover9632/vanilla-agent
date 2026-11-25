"""Shared internals for the M2 repos (docs/plan.md T2.4). Not public API.

Identity is stored as TEXT in the schema; app ids are UUIDv7
(:func:`app.core.ids.new_id`). Repos accept ``UUID | str`` so callers
(routers, the agent loop) pass whatever they already hold, and normalize
here once — comparison semantics then stay string-exact.

Timestamps go through :mod:`app.core.clock` at *call* time (not
`CURRENT_TIMESTAMP` defaults in the DDL) so FakeClock drives every
ordering assertion. JSON columns are dumped compactly with non-ASCII
preserved and loaded back to plain dicts.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from app.core import clock as clock_mod
from app.core import ids

EntityId = UUID | str


def as_entity_id(value: EntityId) -> str:
    """Normalize a caller-supplied entity id to its stored form."""
    if isinstance(value, UUID):
        return str(value)
    text = value.strip()
    if not text:
        raise ValueError("entity id must be a non-empty string")
    return text


def new_entity_id() -> str:
    """Mint a fresh canonical id (UUIDv7 string)."""
    return str(ids.new_id())


def now_iso() -> str:
    """Current wall time, ISO-8601, from the injectable clock."""
    return clock_mod.now().isoformat()


def dumps(payload: Mapping[str, Any] | None) -> str:
    return json.dumps(
        dict(payload) if payload else {}, ensure_ascii=False, separators=(",", ":")
    )


def loads(text: str | None) -> dict[str, Any]:
    if text is None or text == "":
        return {}
    decoded = json.loads(text)
    if not isinstance(decoded, dict):
        # The schema CHECK cannot express "object", only json_valid; a
        # non-object here is upstream corruption, not user input.
        raise TypeError(f"json column holds a non-object: {type(decoded).__name__}")
    return decoded
