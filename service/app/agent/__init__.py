"""The agent runtime (docs/plan.md M4..M8) — the loop, not the transport.

Landing order for M4: :mod:`app.agent.model` (T4.1, the provider-neutral
model seam: request/event DTOs, the ``ModelClient`` protocol, the scripted
client that makes the loop testable offline) ->
:mod:`app.agent.openai_client` (T4.2, the one module allowed to know what an
OpenAI chunk looks like) -> :mod:`app.agent.context` (T4.3, ContextBuilder
feeding on ``ConfigSnapshot``) -> :mod:`app.agent.loop` (T4.4, the turn loop +
run status machine) -> :mod:`app.agent.runner` (T4.5, in-process run
supervision — task ownership, cancel, crash containment, boot reconciliation).
The M4 chain is now complete as a *library*: nothing calls into it until T5.2's
run routes and T5.1's stream. ``app.agent.events`` landed early (T4.4, the
``EventType`` vocabulary the loop emits through an injected sink); its other
half, the ``Event`` envelope with ``seq``/``cursor``, arrives with the streaming
milestone (T5.1) because its consumers are SSE and the DB event_log.

Dependency direction: this package reads ``app.config`` snapshots and writes
through ``app.db`` repos, but *nothing here is imported by them*. The single
exception is what every layer may use — ``app.core``.

What is deliberately **not** here: any provider SDK type, any HTTP framework
type, and any notion of a user. ``ModelClient`` implementations are transports
without identity (§8.2's principal predicate belongs to the repos, and the
loop is the only thing that knows which run it is serving).
"""
