"""Runtime-fact persistence layer (docs/plan.md M2).

Scope rule (ADR-015): only *runtime facts* live here — conversations, runs,
events, tool calls, interrupts, usage, audit. Everything about *what the
agent can do* is ``config/`` files loaded by :mod:`app.config`.

Landing order per docs/plan.md M2 (complete): :mod:`app.db.sqlite` (T2.1,
connection factory + single-writer access layer) -> :mod:`app.db.migrate`
(T2.2, schema history + ``migrations/NNNN_name.sql``) ->
:mod:`app.db.event_log` (T2.3) -> the runtime-fact repos (T2.4:
threads/messages/runs/tool_calls/usage/compactions) ->
:mod:`app.db.artifacts` (T2.5, content-addressed storage) ->
:mod:`app.db.audit` (T2.6, append-only evidence trail — no HTTP write path).

Every repo method takes a :class:`app.core.principal.Principal` and carries no
``user_id`` argument — the §8.2 防呆: the ownership predicate can only come
from the authenticated actor. Tables without a user_id column
(``message_part``/``tool_call``/``event_log``/``compaction``) enforce it with a
JOIN through their parent.

**The one exception is authentication itself.** :mod:`app.db.users` and
:mod:`app.db.sessions` (M3) each have a pre-auth read that cannot take a
principal, because it is how a principal comes into existence: the login
lookup by claimed email, and session resolution by ``sha256(cookie token)``.
Those are keyed by something the caller must already possess or claim, they
return only the columns the auth flow needs, and they are the only such reads
in the layer — everything after resolution is principal-shaped again. The
tradeoff is explicit in §8.11: an email is not a capability, so the register
and login paths need the rate buckets, not a predicate.

Startup order in the app lifespan (T5.2): ``migrate_database()`` first on its
own connection, then ``SqliteDatabase.open()`` for the request/run path.
"""
