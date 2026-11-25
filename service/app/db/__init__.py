"""Runtime-fact persistence layer (docs/plan.md M2).

Scope rule (ADR-015): only *runtime facts* live here — conversations, runs,
events, tool calls, interrupts, usage, audit. Everything about *what the
agent can do* is ``config/`` files loaded by :mod:`app.config`.

Landing order per docs/plan.md M2: :mod:`app.db.sqlite` (T2.1, connection
factory + single-writer access layer) -> migrations (T2.2) -> ``event_log``
repo (T2.3) -> the remaining repos (T2.4–T2.6).
"""
