"""T8.4: the in-process thread-mode store, and the clamp that makes it enforceable.

Three claims, tested separately because they fail separately:

1. **The store is mechanism** — ``(user, thread) → the mode live under this config
   generation`` — with the same lifetime rules as :class:`SessionGrantStore` (generation
   in the key, prune-on-sight, bounded, no persistence). An AST guard says so.
2. **:func:`resolve_thread_mode` is the only honest read** — three consumers (engine,
   prompt, assembler) must get one answer, and an override that this snapshot cannot
   enforce is *refused at the read* rather than obeyed or raised. ``bypass`` is refused
   whatever the policy says: §13-D6 makes it an operator edit, never a dialog outcome.
3. **The failure directions are all stricter, never louder where it hurts** — losing an
   entry returns the thread to the mode its row names, and a refused override cannot
   brick a run (the prompt builder reads this on a live path, where a raise would end it).

Builders mirror ``test_permissions_grants.py`` (each test module owns its construction)
because the two stores are the same shape by decision, and a reader who has seen one
should recognize the other.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from app.config.merge import Origin
from app.config.schema import (
    HookConfig,
    MCPConfig,
    PermissionMode,
    PermissionsConfig,
    PluginsConfig,
    Settings,
    ToolConfig,
)
from app.config.snapshot import ConfigSnapshot
from app.core.clock import DEFAULT_FAKE_START
from app.permissions.thread_modes import (
    DEFAULT_MAX_THREADS,
    ThreadMode,
    ThreadModeStore,
    resolve_thread_mode,
)

APP_ROOT = Path(__file__).resolve().parents[2] / "app"
MODES_PATH = APP_ROOT / "permissions/thread_modes.py"

USER_A = "11111111-1111-1111-1111-111111111111"
USER_B = "22222222-2222-2222-2222-222222222222"
GEN = 1


def snapshot(
    *,
    version: int = GEN,
    allowed: list[str] | None = None,
    disallow_bypass: bool = True,
) -> ConfigSnapshot:
    """A snapshot whose *mode vocabulary* is the interesting part.

    ``allowed`` defaults to the shipped three (``settings.yaml:76``), and
    ``permissions.yaml`` is built with the real ``policy`` block so the bypass tests
    cannot pass by accident on a default.
    """
    settings: dict[str, Any] = {
        "provider": {
            "base_url": "https://llm.example.com/v1",
            "api_key": "sk-test-not-a-real-key",
            "model_name": "m",
        }
    }
    if allowed is not None:
        settings["permissions"] = {"allowed_modes": allowed}
    perms = PermissionsConfig.model_validate(
        {"policy": {"disallow_bypass": disallow_bypass}}
    )
    return ConfigSnapshot(
        version=version,
        loaded_at=DEFAULT_FAKE_START,
        sources=(),
        settings=Settings.model_validate(settings),
        tools=ToolConfig(),
        permissions=perms,
        hooks=HookConfig(),
        mcp=MCPConfig(),
        plugins=PluginsConfig(),
        rule_origins=tuple(
            Origin("config/permissions.yaml", i, line=10 + i)
            for i in range(len(perms.rules))
        ),
    )


def store(**kw: Any) -> ThreadModeStore:
    return ThreadModeStore(**kw)


# ---------------------------------------------------------------------------
# 1. the store: keys, lifetime, bounds
# ---------------------------------------------------------------------------


def test_a_mode_is_remembered_per_user_thread_and_generation() -> None:
    s = store()
    s.set_mode(user_id=USER_A, thread_id="t1", mode=PermissionMode.PLAN, generation=GEN)
    record = s.get_mode(user_id=USER_A, thread_id="t1", generation=GEN)
    assert record is not None
    assert record == ThreadMode(
        user_id=USER_A, thread_id="t1", mode=PermissionMode.PLAN, generation=GEN
    )
    # A different conversation, or a different account, cannot see it: the thread is the
    # boundary the user was looking at when they approved, and the user is the owner.
    assert s.get_mode(user_id=USER_B, thread_id="t1", generation=GEN) is None
    assert s.get_mode(user_id=USER_A, thread_id="t2", generation=GEN) is None


def test_a_reload_invalidates_the_override_by_generation_not_by_timer() -> None:
    """§13-D4's lifetime, identical to grants': a snapshot that moved makes the old
    approval unmatchable, and nothing here needed a SIGHUP hook or an expiry clock."""
    s = store()
    s.set_mode(
        user_id=USER_A, thread_id="t1", mode=PermissionMode.ACCEPT_EDITS, generation=GEN
    )
    assert s.get_mode(user_id=USER_A, thread_id="t1", generation=GEN + 1) is None
    # Read-miss on a stale entry prunes it, so the table cannot accumulate shells that
    # only a restart would clear.
    assert s.observed_threads() == 0


def test_resetting_moves_to_the_end_and_keeps_one_entry_per_thread() -> None:
    s = store(max_threads=2)
    s.set_mode(user_id=USER_A, thread_id="t1", mode=PermissionMode.PLAN, generation=GEN)
    s.set_mode(user_id=USER_A, thread_id="t2", mode=PermissionMode.PLAN, generation=GEN)
    # Re-approval of t1 (the LRU thread) must not evict t1 to make room for itself.
    s.set_mode(
        user_id=USER_A, thread_id="t1", mode=PermissionMode.DEFAULT, generation=GEN
    )
    assert s.observed_threads() == 2
    got = s.get_mode(user_id=USER_A, thread_id="t1", generation=GEN)
    assert got is not None and got.mode is PermissionMode.DEFAULT
    # …and one thread has exactly one live mode: a second write replaces, never stacks.
    s.set_mode(user_id=USER_A, thread_id="t1", mode=PermissionMode.PLAN, generation=GEN)
    assert len(s) == 2
    again = s.get_mode(user_id=USER_A, thread_id="t1", generation=GEN)
    assert again is not None and again.mode is PermissionMode.PLAN


def test_the_store_is_bounded_and_evicts_the_least_recently_used_thread() -> None:
    s = store(max_threads=DEFAULT_MAX_THREADS)
    for i in range(DEFAULT_MAX_THREADS + 5):
        s.set_mode(
            user_id=USER_A, thread_id=f"t{i}", mode=PermissionMode.PLAN, generation=GEN
        )
    assert s.observed_threads() == DEFAULT_MAX_THREADS
    assert s.get_mode(user_id=USER_A, thread_id="t0", generation=GEN) is None
    assert (
        s.get_mode(
            user_id=USER_A, thread_id=f"t{DEFAULT_MAX_THREADS + 4}", generation=GEN
        )
        is not None
    )


def test_a_miss_never_grows_the_store() -> None:
    """A lookup must not be a way to allocate memory — the same rule the rate limiter
    follows, and the reason ``get_mode`` returns rather than defaulting into the dict."""
    s = store()
    assert s.get_mode(user_id=USER_A, thread_id="nobody", generation=GEN) is None
    assert s.observed_threads() == 0


def test_identity_segments_and_the_mode_vocabulary_are_checked_at_the_write() -> None:
    s = store()
    for bad in ("", "   "):
        with pytest.raises(ValueError, match="non-empty"):
            s.set_mode(
                user_id=bad, thread_id="t1", mode=PermissionMode.PLAN, generation=GEN
            )
        with pytest.raises(ValueError, match="non-empty"):
            s.set_mode(
                user_id=USER_A, thread_id=bad, mode=PermissionMode.PLAN, generation=GEN
            )
    # A value outside the enum can never match at read time, so it is refused at the write
    # rather than stored as a silently inert entry.
    with pytest.raises(ValueError, match="unknown permission mode"):
        s.set_mode(user_id=USER_A, thread_id="t1", mode="loose", generation=GEN)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="max_threads"):
        store(max_threads=0)


def test_a_string_mode_is_normalized_because_the_enum_is_a_strenum() -> None:
    """The trap this closes: ``PermissionMode.BYPASS == "bypass"`` is True, so a raw
    string stored as-is would pass a membership clamp while failing an ``is`` test —
    a bypass override that dodges the §13-D6 refusal. Normalizing at the write makes the
    read's ``is`` comparisons mean what they say."""
    s = store()
    s.set_mode(user_id=USER_A, thread_id="t1", mode="bypass", generation=GEN)  # type: ignore[arg-type]
    record = s.get_mode(user_id=USER_A, thread_id="t1", generation=GEN)
    assert record is not None
    assert record.mode is PermissionMode.BYPASS
    assert (
        resolve_thread_mode(
            s,
            snapshot=snapshot(disallow_bypass=False, allowed=["default", "bypass"]),
            user_id=USER_A,
            thread_id="t1",
            fallback=PermissionMode.DEFAULT,
        )
        is PermissionMode.DEFAULT
    )


def test_clear_and_drop_thread_report_what_they_freed() -> None:
    s = store()
    s.set_mode(user_id=USER_A, thread_id="t1", mode=PermissionMode.PLAN, generation=GEN)
    s.set_mode(user_id=USER_B, thread_id="t1", mode=PermissionMode.PLAN, generation=GEN)
    assert s.drop_thread(user_id=USER_A, thread_id="t1") is True
    assert s.drop_thread(user_id=USER_A, thread_id="t1") is False
    assert s.clear() == 1
    assert len(s) == 0


def test_the_store_is_mechanism_and_holds_no_io() -> None:
    """Same guard as grants': nothing here may persist an override. A durable mode is a
    second configuration source that no review ever read (ADR-015), and ADR-012 says an
    interrupt's effect is exactly the thing that must NOT be written to the database."""
    tree = ast.parse(MODES_PATH.read_text(encoding="utf-8"))
    imported = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    app_imports = {m for m in imported if m == "app" or m.startswith("app.")}
    assert app_imports <= {"app.config.schema", "app.config.snapshot"}, app_imports
    io = {"sqlite3", "pickle", "shelve", "os", "pathlib", "subprocess", "socket"}
    assert not {m for m in imported if m.split(".")[0] in io}, imported
    assert "json" not in imported, "an override is not a document anyone serializes"


# ---------------------------------------------------------------------------
# 2. resolve_thread_mode: the clamp, and the answer when there is nothing to clamp
# ---------------------------------------------------------------------------


def test_no_store_and_no_entry_both_answer_the_fallback() -> None:
    snap = snapshot()
    assert (
        resolve_thread_mode(
            None,
            snapshot=snap,
            user_id=USER_A,
            thread_id="t1",
            fallback=PermissionMode.DEFAULT,
        )
        is PermissionMode.DEFAULT
    )
    assert (
        resolve_thread_mode(
            store(),
            snapshot=snap,
            user_id=USER_A,
            thread_id="t1",
            fallback=PermissionMode.ACCEPT_EDITS,
        )
        is PermissionMode.ACCEPT_EDITS
    )


def test_an_allowed_override_answers_and_the_row_stays_untouched() -> None:
    s = store()
    s.set_mode(user_id=USER_A, thread_id="t1", mode=PermissionMode.PLAN, generation=GEN)
    assert (
        resolve_thread_mode(
            s,
            snapshot=snapshot(),
            user_id=USER_A,
            thread_id="t1",
            fallback=PermissionMode.DEFAULT,
        )
        is PermissionMode.PLAN
    )
    # Reading is not consuming: the override survives until it is refused, replaced,
    # out-generational, or evicted. (The ``thread.permission_mode`` column is never in
    # this picture at all — no path here writes it.)
    assert s.observed_threads() == 1


@pytest.mark.parametrize("disallow_bypass", [True, False])
@pytest.mark.parametrize(
    "allowed",
    [
        ["default", "plan", "acceptEdits"],
        ["default", "plan", "acceptEdits", "bypass"],
    ],
)
def test_bypass_is_never_an_override(disallow_bypass: bool, allowed: list[str]) -> None:
    """Four configurations, one answer. The offer set the approval writes already excludes
    ``bypass``, so a store entry naming it is a row nobody approved — and the settings that
    legitimately allow bypass (an operator's choice, at thread creation) must not become a
    back door for a runtime override."""
    s = store()
    s.set_mode(
        user_id=USER_A, thread_id="t1", mode=PermissionMode.BYPASS, generation=GEN
    )
    assert (
        resolve_thread_mode(
            s,
            snapshot=snapshot(disallow_bypass=disallow_bypass, allowed=allowed),
            user_id=USER_A,
            thread_id="t1",
            fallback=PermissionMode.DEFAULT,
        )
        is PermissionMode.DEFAULT
    )
    assert s.observed_threads() == 0, (
        "the refused entry is dropped, not retried per call"
    )


def test_a_mode_the_snapshot_stopped_offering_is_refused_and_pruned(
    caplog: pytest.LogCaptureFixture,
) -> None:
    s = store()
    s.set_mode(
        user_id=USER_A, thread_id="t1", mode=PermissionMode.ACCEPT_EDITS, generation=GEN
    )
    tight = snapshot(allowed=["default", "plan"], version=GEN)
    assert (
        resolve_thread_mode(
            s,
            snapshot=tight,
            user_id=USER_A,
            thread_id="t1",
            fallback=PermissionMode.DEFAULT,
        )
        is PermissionMode.DEFAULT
    )
    assert "not enforceable" in caplog.text
    # One warning per entry, not per call: three readers ask on every turn, and a live
    # log line per tool call would bury the finding. The prune is what makes that true.
    caplog.clear()
    resolve_thread_mode(
        s,
        snapshot=tight,
        user_id=USER_A,
        thread_id="t1",
        fallback=PermissionMode.DEFAULT,
    )
    assert caplog.text == ""


def test_the_clamp_governs_overrides_only_never_the_fallback() -> None:
    """A thread *created* in bypass (when the operator allows it) is legitimate: the clamp
    refuses to switch a thread INTO bypass at runtime, and must not quietly downgrade the
    mode the user asked for at creation."""
    s = store()
    assert (
        resolve_thread_mode(
            s,
            snapshot=snapshot(disallow_bypass=False, allowed=["default", "bypass"]),
            user_id=USER_A,
            thread_id="t1",
            fallback=PermissionMode.BYPASS,
        )
        is PermissionMode.BYPASS
    )


def test_a_stale_generation_is_not_a_clamp_and_logs_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The ordinary reload case: the override simply no longer applies. Warning here would
    mean every run after a SIGHUP claimed a configuration problem that is not one."""
    s = store()
    s.set_mode(user_id=USER_A, thread_id="t1", mode=PermissionMode.PLAN, generation=7)
    assert (
        resolve_thread_mode(
            s,
            snapshot=snapshot(version=8),
            user_id=USER_A,
            thread_id="t1",
            fallback=PermissionMode.DEFAULT,
        )
        is PermissionMode.DEFAULT
    )
    assert caplog.text == ""
