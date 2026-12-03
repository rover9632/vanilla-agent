"""In-process session grants (docs/plan.md T7.4, ADR-009, §13-D4).

The one runtime-mutable authorization in the system, chosen to be the weakest
kind available: a remembered approval lives in this process's memory under the
config generation that minted it, and it is gone on restart or reload. Nothing
here writes the database and nothing here writes a config file — a persisted
grant would be a second rule source that no review ever read (ADR-015 keeps
``config/permissions.yaml`` as the only authored rule set; §13-D6 also refuses the
softer version of the same hole — the service renders no "suggested rule", because
a user with no power to edit config should not be walked to the edit either).

Why the key is ``(user, thread, pattern)``:

* **thread, not run**: "allow git in this conversation" is the sentence a user
  means, and a run boundary that silently re-asks reads as a tool that
  disagrees with itself. **Thread, not user**: one approval in thread A must
  not bless thread B, because the thread is the thing whose context the user
  was looking at when they clicked yes. It is the same boundary
  :class:`app.tools.builtin.shell.ShellSessions` remembers ``cd`` under — one
  shape for "per-thread state that dies with the process", so a reader who has
  seen one has seen the lifetime rules of both.
* **pattern, not arguments**: a grant is rule-shaped, so it is spelled and
  matched with the rule grammar (:mod:`app.permissions.rules`). Two matchers
  would eventually disagree, and the disagreement would be measured in calls
  that got through.
* **generation, not a timer**: §13-D4 fixes the lifetime at "this process and
  this config generation", so the snapshot ``version`` is part of the grant's
  identity and a run built from another generation simply cannot match. An
  expiry timestamp would advertise a TTL that was explicitly decided against,
  and a SIGHUP hook would be wrong for exactly the runs that matter: an
  in-flight run keeps its birth snapshot (invariant #6), so its grants have to
  die with that generation whether or not anything told this object. Stale
  entries are dropped on sight (:meth:`SessionGrantStore._pruned`).

Two properties an operator must not be misled about:

* **A grant can only downgrade an ``ask``.** The engine
  (:mod:`app.permissions.engine`) applies it there and nowhere else: a ``deny``
  — authored rule or plan floor — outranks it. The point of ``deny`` is that
  whoever runs this box said no on the user's behalf, and a click in a chat
  window cannot undo that. This is also why there is no ``always`` effect and
  no durable scope here at all.
* **The pattern must come from the engine, never from the client.** A resolve
  request that carried its own pattern would let a user answer an ask for
  ``bash(git status)`` by granting ``bash`` — the self-approval hole §8's risk
  table names. So the only sanctioned write is: the engine puts a
  ``grant_pattern`` on the result, T8.2 records it with the pending interrupt,
  and the resolve handler re-grants *that string* after checking it against
  the stored one. :meth:`SessionGrantStore.grant` is mechanism, not policy;
  the policy is the caller's, and this is the sentence that says so.

Not thread-safe and does not need to be: every caller is on the one event loop
(ADR-014) and no method awaits.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import Final

from app.permissions.rules import (
    ParsedPattern,
    candidate_principals,
    parse_pattern,
    rule_matches,
)

__all__ = [
    "DEFAULT_MAX_PATTERNS_PER_THREAD",
    "DEFAULT_MAX_THREADS",
    "SessionGrant",
    "SessionGrantStore",
    "covers",
    "grantable_pattern",
]

#: Threads whose approvals this process remembers. Open registration means an
#: unbounded dict here is a memory leak with a login endpoint attached (the
#: :class:`~app.core.ratelimit.RateLimiter` reasoning); eviction costs a re-ask,
#: never a wrong answer.
DEFAULT_MAX_THREADS: Final = 1024

#: Patterns remembered for one thread. A thread that has approved more distinct
#: shapes than this has outgrown "remember what I just said yes to", and the
#: direction of the resulting error is safe (the next such call asks again).
DEFAULT_MAX_PATTERNS_PER_THREAD: Final = 32

_THREAD_KEY = tuple[str, str]


@dataclass(frozen=True)
class SessionGrant:
    """One remembered approval, and the only thing this package stores.

    ``generation`` is the :attr:`app.config.snapshot.ConfigSnapshot.version`
    this grant was minted under — the §13-D4 lifetime, carried as data rather
    than as a clock reading. There is deliberately no timestamp field: nothing
    expires on a schedule here, and an unused time column is how a store ends
    up believed to have a TTL it does not have.
    """

    user_id: str
    thread_id: str
    pattern: str
    generation: int


class SessionGrantStore:
    """``(user, thread, pattern)`` → still valid under this config generation.

    Lookup, not judgement: the store answers "does a live grant cover this
    call?" and never decides what a grant should be worth. Which pattern is
    offerable, and that only asks are downgradable, are the engine's
    (T7.3's :class:`~app.permissions.engine.PermissionEngine`).

    Matching uses the rule matcher with ``effect="allow"`` — so a composite
    target (a ``bash`` chain, ``move_file``'s two sides) needs **every**
    candidate covered by the pattern, exactly as an allow rule does. A grant
    that covered only the head of `git status; rm -rf /` would be a scope no
    user approved.

    Which of several matching grants is reported is the *earliest issued* one:
    the answer is the same for all of them (the call is covered), and picking
    a "narrowest" winner would reintroduce at the grant layer the specificity
    ordering ADR-009 deliberately threw away for rules.
    """

    def __init__(
        self,
        *,
        max_threads: int = DEFAULT_MAX_THREADS,
        max_patterns_per_thread: int = DEFAULT_MAX_PATTERNS_PER_THREAD,
    ) -> None:
        if max_threads < 1:
            raise ValueError(f"max_threads must be >= 1 (got {max_threads})")
        if max_patterns_per_thread < 1:
            raise ValueError(
                f"max_patterns_per_thread must be >= 1 (got {max_patterns_per_thread})"
            )
        self._max_threads = max_threads
        self._max_per_thread = max_patterns_per_thread
        #: Insertion/touch order, so eviction drops the least recently used
        #: *thread* rather than an arbitrary one. Inner dicts keep grant order,
        #: which is what makes :meth:`match` report the earliest covering
        #: approval instead of a hash-dependent one.
        self._by_thread: OrderedDict[
            _THREAD_KEY, dict[str, tuple[ParsedPattern, SessionGrant]]
        ] = OrderedDict()

    def grant(
        self,
        *,
        user_id: str,
        thread_id: str,
        pattern: str,
        generation: int,
    ) -> SessionGrant:
        """Remember ``pattern`` for one thread under one config generation.

        ``generation`` must be the version of the snapshot the *asking* run was
        built from — not the live one. A reload between the ask and the answer
        means the approval was given under a config that no longer exists, and
        minting it into the new generation would be exactly the leak §13-D4
        closes; minting it under the run's own version instead keeps that run's
        later calls quiet (its snapshot cannot move, invariant #6) and expires
        the moment the thread starts a run of a newer generation.

        The pattern is compiled here, so a malformed one is refused at the
        write (:class:`~app.permissions.rules.PatternSyntaxError`) instead of
        becoming a match that silently never fires — the T7.1 rule for authored
        rules, inherited by grants. Re-granting the same pattern is an update
        (it moves to the end and takes the new generation), never a duplicate.
        """
        user = _checked("user_id", user_id)
        thread = _checked("thread_id", thread_id)
        parsed = parse_pattern(pattern)
        grant = SessionGrant(
            user_id=user, thread_id=thread, pattern=parsed.raw, generation=generation
        )
        key: _THREAD_KEY = (user, thread)
        entries = self._pruned(key, generation)
        if entries is None:
            entries = {}
            self._by_thread[key] = entries
        # Re-granting moves the pattern to the end of its thread's list: the
        # dict keeps an updated key at its original position, so "the oldest
        # pattern is the one that goes" would otherwise punish exactly the
        # approvals a user has just reaffirmed.
        entries.pop(parsed.raw, None)
        entries[parsed.raw] = (parsed, grant)
        self._by_thread.move_to_end(key)
        while len(entries) > self._max_per_thread:
            # Oldest pattern goes first: a thread's approvals are newest and
            # most relevant at the end, and losing an old one means re-asking.
            entries.pop(next(iter(entries)))
        while len(self._by_thread) > self._max_threads:
            self._by_thread.popitem(last=False)
        return grant

    def match(
        self,
        *,
        user_id: str,
        thread_id: str,
        tool_name: str,
        target: str | None,
        generation: int,
    ) -> SessionGrant | None:
        """The live grant covering this call, or ``None``.

        ``target`` is the spec's permission target, decomposed into candidates
        by the same function the rule layer uses — one call is one shape, not
        one shape per consumer.
        """
        key: _THREAD_KEY = (
            _checked("user_id", user_id),
            _checked("thread_id", thread_id),
        )
        entries = self._pruned(key, generation)
        if entries is None:
            return None
        candidates = candidate_principals(tool_name, target)
        for parsed, grant in entries.values():
            if rule_matches(parsed, tool_name, "allow", candidates):
                self._by_thread.move_to_end(key)
                return grant
        return None

    def forget_thread(self, *, user_id: str, thread_id: str) -> bool:
        """Drop one thread's grants (a thread being cleaned up)."""
        key: _THREAD_KEY = (
            _checked("user_id", user_id),
            _checked("thread_id", thread_id),
        )
        return self._by_thread.pop(key, None) is not None

    def clear(self) -> int:
        """Drop everything; returns the number of grants freed.

        The restart case needs no call — a new process starts empty — so this
        exists for tests and for an operator-facing "forget what this process
        has remembered" action, mirroring :meth:`app.core.ratelimit.RateLimiter.
        reset`.
        """
        freed = len(self)
        self._by_thread.clear()
        return freed

    def observed_threads(self) -> int:
        """How many threads currently hold grants (a memory gauge)."""
        return len(self._by_thread)

    def __len__(self) -> int:
        return sum(len(entries) for entries in self._by_thread.values())

    # --- internals -------------------------------------------------------------

    def _pruned(
        self, key: _THREAD_KEY, generation: int
    ) -> dict[str, tuple[ParsedPattern, SessionGrant]] | None:
        """This thread's live grants, or ``None`` when it holds none.

        Mutates on purpose: entries minted under another config generation are
        unreachable by definition (§13-D4), so they are dropped on sight rather
        than kept to be swept later, and a thread emptied that way loses its
        dict so the table cannot accumulate shells. A miss on an unknown thread
        allocates nothing — a lookup must not be a way to grow this store.
        """
        entries = self._by_thread.get(key)
        if entries is None:
            return None
        for pattern in [
            p for p, (_, grant) in entries.items() if grant.generation != generation
        ]:
            del entries[pattern]
        if not entries:
            self._by_thread.pop(key, None)
            return None
        return entries


def _checked(name: str, value: str) -> str:
    """A non-empty identity string, as :class:`app.core.principal.Principal`
    already guarantees — re-checked here because the store's key IS its
    security boundary, and an empty segment would collide across principals."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"SessionGrantStore {name} must be a non-empty string")
    return value


def grantable_pattern(tool_name: str, target: str | None) -> str | None:
    """The exact pattern spelling of this call, or ``None``.

    ``bash(git status)`` for a command, ``write_file(src/a.py)`` for a path.
    ``None`` means "no session scope is expressible for this call", which the
    engine turns into a one-shot approval offer instead. Three shapes reach it:

    * **No target** (``target is None``): a tool that exposes no permission
      principal can only be named by its bare tool name, and that would bless
      *every* call of that tool for the thread — a wider thing than "remember
      what I just approved" means.
    * **A target that decomposes** (a ``bash`` chain, ``move_file``'s two
      sides): one pattern cannot cover several candidates under allow
      semantics, so the exact spelling is *dead on arrival* — it would be
      remembered and never match again. A wider spelling (one segment's family)
      would remember more than the user saw. Asking again next time beats both.
    * **A target the grammar cannot spell**: a search pattern (``**/*.py``
      carries a middle star), a lone ``*``, an over-long command. Nothing is
      escaped, truncated, or otherwise massaged to make it fit — the grammar
      has no escape character precisely so that what a reviewer reads is what
      matches (T7.1), and a grant minted from a mutated target would remember
      a different call than the one the user saw.
    """
    if not tool_name or not target:
        return None
    if len(candidate_principals(tool_name, target)) != 1:
        return None
    candidate = f"{tool_name}({target})"
    try:
        parse_pattern(candidate)
    except ValueError:  # PatternSyntaxError: the grammar refused the spelling
        return None
    return candidate


def covers(pattern: str, *, tool_name: str, target: str | None) -> bool:
    """Whether this grant spelling actually answers that call.

    The same allow semantics the store applies at match time, exposed for the
    engine's offer decision: an ask rule fires on *any* candidate, so its own
    pattern does not necessarily cover the whole call that triggered it
    (``bash(git *)`` asks for ``git status; rm -rf /`` but would not answer it).
    Offering a scope that cannot cover the next identical call is worse than
    offering ``once`` — the user would approve and be asked again.
    """
    parsed = parse_pattern(pattern)
    return rule_matches(
        parsed, tool_name, "allow", candidate_principals(tool_name, target)
    )
