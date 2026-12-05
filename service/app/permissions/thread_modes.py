"""In-process thread permission-mode overrides (docs/plan.md T8.4, ADR-012, §13-D4).

A plan approval changes which permission *mode* a thread runs under, and that change is
the second runtime-mutable authorization in the system. It is deliberately built exactly
like the first one (:class:`app.permissions.grants.SessionGrantStore`, T7.4): it lives in
this process's memory, keyed by the config generation that minted it, and nothing here
writes the database or a config file.

Why in memory rather than in ``thread.permission_mode`` (which is a real column and would
survive a restart):

* **ADR-012's rule**: an interrupt's *fact* is durable, its *effect* is not. The approval
  itself is in the ``interrupt`` row — what was offered, what was chosen, who answered;
  what that answer unlocks is process state. The column would turn one click in a chat
  window into a permanent property of the conversation that no review ever read.
* **The failure direction is the safe one.** Losing the override returns the thread to the
  mode recorded at creation, which is a posture the user chose deliberately and which
  :func:`app.agent.context._resolve_mode` already validates against ``allowed_modes``.
* **No sweeper needed.** The generation is part of the key, so a ``kill -HUP`` that
  tightened ``allowed_modes`` invalidates the entry by construction rather than by a hook
  (§13-D4's argument, inherited verbatim).

:func:`resolve_thread_mode` is the **only** way to read this store. Three consumers ask
the same question — the permission engine (what may this call do), the system prompt
(what was the model told it may do), and the run assembler (what mode is this run born
with) — and if each consulted the dict itself they would eventually disagree, which is
the one failure mode that turns a permission mode into a lie. The helper also clamps:
an override naming a mode this snapshot does not offer, or naming ``bypass``, is dropped
rather than obeyed.

Not thread-safe and does not need to be: every caller is on the one event loop (ADR-014)
and no method awaits.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from app.config.schema import PermissionMode
from app.config.snapshot import ConfigSnapshot

__all__ = [
    "DEFAULT_MAX_THREADS",
    "ThreadMode",
    "ThreadModeStore",
    "enforceable",
    "enforceable_mode",
    "resolve_thread_mode",
]


def enforceable(snapshot: ConfigSnapshot, mode: PermissionMode) -> bool:
    """Whether this snapshot may enforce ``mode`` as a **runtime override**.

    The rule, stated once for the two places that need it: a reader refusing a stored entry
    (:func:`enforceable_mode`) and a writer deciding whether an approval's choice can be
    honored at all (:meth:`app.hitl.plans.PlanModes._enforce`). Without the second use the
    writer would need its own copy of "bypass is never reachable this way", and a rule that
    lives in two places is one rename away from a thread being switched into a mode the
    configuration forbids.
    """
    return _refusal(mode, snapshot.settings.permissions.allowed_modes) is None


log = logging.getLogger("app.permissions.thread_modes")

#: Threads whose switched mode this process remembers. The same gauge
#: :data:`app.permissions.grants.DEFAULT_MAX_THREADS` uses, for the same reason: open
#: registration means an unbounded dict here is a memory leak with a login endpoint
#: attached, and eviction costs a re-approval, never a wrong answer.
DEFAULT_MAX_THREADS: Final = 1024

_THREAD_KEY = tuple[str, str]


@dataclass(frozen=True)
class ThreadMode:
    """One thread's switched mode, and the only thing this package stores.

    ``generation`` is the :attr:`app.config.snapshot.ConfigSnapshot.version` the approval
    was answered under — §13-D4's lifetime carried as data rather than as a clock reading.
    There is deliberately no timestamp field (the grants record says why): an unused time
    column is how a store ends up believed to have a TTL it does not have.
    """

    user_id: str
    thread_id: str
    mode: PermissionMode
    generation: int


class ThreadModeStore:
    """``(user, thread)`` → the mode this process is enforcing instead of the row's.

    Lookup, not judgement: which modes may be offered at all is the snapshot's
    (``settings.permissions.allowed_modes``), and the one mode that may never be reached
    this way is ``bypass`` — both enforced by :func:`resolve_thread_mode`, never here.
    Keeping the store dumb is the grants split reproduced: a write that cannot be
    represented is refused at the write (the type check below), and a value that becomes
    unenforceable later is refused at the read.
    """

    def __init__(self, *, max_threads: int = DEFAULT_MAX_THREADS) -> None:
        if max_threads < 1:
            raise ValueError(f"max_threads must be >= 1 (got {max_threads})")
        self._max_threads = max_threads
        #: Insertion/touch order so eviction drops the least recently used thread —
        #: losing an old thread's mode means it re-asks, which is the safe direction.
        self._by_thread: OrderedDict[_THREAD_KEY, ThreadMode] = OrderedDict()

    def set_mode(
        self,
        *,
        user_id: str,
        thread_id: str,
        mode: PermissionMode,
        generation: int,
    ) -> ThreadMode:
        """Remember ``mode`` for one thread under one config generation.

        The **only** write entry point, and :mod:`app.hitl.plans` is its sole sanctioned
        caller — a second writer would be a way to change a thread's approval posture with
        no interrupt row to point at, which is §8's self-approval hole wearing different
        clothes. ``tests/unit/test_permissions_thread_modes.py`` scans the tree for call
        sites, the same guard :meth:`SessionGrantStore.grant` carries.

        ``mode`` is normalized through :class:`PermissionMode` here rather than trusted,
        because ``PermissionMode`` is a ``StrEnum`` and a raw ``"bypass"`` string would
        otherwise compare equal to the member at the read while failing an ``is`` test —
        the worst failure for a permission fact, silently inert instead of loud. What is
        *offerable* is policy and lives in :func:`resolve_thread_mode`; this method only
        refuses a value the vocabulary does not contain.
        """
        user = _checked("user_id", user_id)
        thread = _checked("thread_id", thread_id)
        try:
            member = PermissionMode(mode)
        except ValueError as exc:
            raise ValueError(
                f"unknown permission mode {mode!r} for thread {thread}: "
                "an override outside the enum can never match at read time"
            ) from exc
        record = ThreadMode(
            user_id=user, thread_id=thread, mode=member, generation=generation
        )
        key: _THREAD_KEY = (user, thread)
        # Re-approval moves the thread to the end (a dict keeps an updated key at its
        # original position, so "oldest goes first" would otherwise punish the thread the
        # user just switched) and replaces the mode — one thread has exactly one live mode.
        self._by_thread.pop(key, None)
        self._by_thread[key] = record
        while len(self._by_thread) > self._max_threads:
            self._by_thread.popitem(last=False)
        return record

    def get_mode(
        self, *, user_id: str, thread_id: str, generation: int
    ) -> ThreadMode | None:
        """This thread's stored override, or ``None`` when it holds none.

        An entry minted under another config generation is unreachable by definition
        (§13-D4), so it is dropped on sight rather than kept to be swept later — and a
        thread emptied that way loses its slot so the table cannot accumulate shells. A
        miss on an unknown thread allocates nothing: a lookup must not be a way to grow
        this store.

        Callers should go through :func:`resolve_thread_mode` instead of this method; the
        raw read skips the clamp, and the clamp is the part that keeps
        ``allowed_modes``/``disallow_bypass`` true.
        """
        key: _THREAD_KEY = (
            _checked("user_id", user_id),
            _checked("thread_id", thread_id),
        )
        record = self._by_thread.get(key)
        if record is None:
            return None
        if record.generation != generation:
            self._by_thread.pop(key, None)
            return None
        self._by_thread.move_to_end(key)
        return record

    def drop_thread(self, *, user_id: str, thread_id: str) -> bool:
        """Forget one thread's override (used by the clamp, and by a thread being deleted)."""
        key: _THREAD_KEY = (
            _checked("user_id", user_id),
            _checked("thread_id", thread_id),
        )
        return self._by_thread.pop(key, None) is not None

    def clear(self) -> int:
        """Drop everything; returns the number of entries freed.

        The restart case needs no call — a new process starts empty — so this exists for
        tests and for an operator-facing "forget what this process switched", mirroring
        :meth:`SessionGrantStore.clear`.
        """
        freed = len(self)
        self._by_thread.clear()
        return freed

    def observed_threads(self) -> int:
        """How many threads currently hold an override (a memory gauge)."""
        return len(self._by_thread)

    def __len__(self) -> int:
        return len(self._by_thread)


def enforceable_mode(
    store: ThreadModeStore | None,
    *,
    snapshot: ConfigSnapshot,
    user_id: str,
    thread_id: str,
) -> PermissionMode | None:
    """This thread's live override, when one exists **and this snapshot can enforce it**.

    ``None`` means "ask the row": absent, out of generation, or refused by one of three
    clamps. Each clamp refuses rather than raising, because one of the readers is
    :meth:`app.agent.context.ContextBuilder.build`, where an exception would end a live run
    as ``run.failed`` — and "this config no longer offers that mode" has exactly one correct
    answer, which is to enforce the state the row already names.

    * **not in ``allowed_modes``** — the operator removed the mode. Generation-keying makes
      this unreachable for a write this process minted, so reaching it means a hand-built
      entry: refused, logged once (the entry is dropped, so the warning cannot repeat per
      call), and the row answers.
    * **``bypass``** — refused *unconditionally*, policy or not. §13-D6 says the product has
      no bypass tier: an operator reaches it by editing ``config/permissions.yaml``, never by
      clicking a card. An override naming it is therefore not an approval this system ever
      granted, and obeying it would make the offer-set rule — the one defense against a plan
      approval widening a thread past what the user read — a suggestion.
    * **not a :class:`PermissionMode`** — :meth:`ThreadModeStore.set_mode` normalizes, so
      reaching this means a row whose enum member no longer exists: absent, never guessed at.
    """
    if store is None:
        return None
    record = store.get_mode(
        user_id=user_id, thread_id=thread_id, generation=snapshot.version
    )
    if record is None:
        return None
    mode = record.mode
    allowed = snapshot.settings.permissions.allowed_modes
    reason = _refusal(mode, allowed)
    if reason is not None:
        store.drop_thread(user_id=user_id, thread_id=thread_id)
        log.warning(
            "a thread mode override (%s) is not enforceable under this snapshot: %s",
            mode.value,
            reason,
        )
        return None
    return mode


def resolve_thread_mode(
    store: ThreadModeStore | None,
    *,
    snapshot: ConfigSnapshot,
    user_id: str,
    thread_id: str,
    fallback: PermissionMode,
) -> PermissionMode:
    """The mode this thread is enforced under right now — one answer, three readers.

    :func:`enforceable_mode` plus a caller-supplied fallback, spelled out because "no
    override" is a question only the caller can answer: a new run's fallback is its thread
    row, a live run's prompt and gate both use the mode they were born with. Returning that
    fallback is not a degradation anyone needs to apologize for — no override means "the
    mode the user chose when they opened this conversation".
    """
    return (
        enforceable_mode(store, snapshot=snapshot, user_id=user_id, thread_id=thread_id)
        or fallback
    )


def _refusal(mode: PermissionMode, allowed: Sequence[PermissionMode]) -> str | None:
    """Why this mode may not be enforced right now, or ``None`` when it may.

    ``allowed`` is ``settings.permissions.allowed_modes`` — the same list
    :func:`app.agent.context._resolve_mode` membership-tests a thread's requested mode
    against, so "an override to a mode this snapshot refuses to serve" and "a thread
    created asking for a mode this snapshot refuses to serve" fail in the same way.
    """
    if mode is PermissionMode.BYPASS:
        return (
            "bypass is never reachable through a runtime override (§13-D6: it is an "
            "operator edit, not a dialog outcome)"
        )
    if mode not in allowed:
        return f"mode {mode.value!r} is not in settings.permissions.allowed_modes"
    return None


def _checked(name: str, value: str) -> str:
    """A non-empty identity string, as :class:`app.core.principal.Principal` already
    guarantees — re-checked because the key IS the security boundary, and an empty segment
    would collide across principals (the grants module's reasoning, unchanged)."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"ThreadModeStore {name} must be a non-empty string")
    return value
