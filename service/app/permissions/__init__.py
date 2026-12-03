"""The permission engine (docs/plan.md M7, ADR-009).

Reads configuration, never writes it: the only rule source is
``config/permissions.yaml`` merged into ``ConfigSnapshot.permissions``
(ADR-015). Authorizations granted at runtime live in a process-local store
scoped to the config generation that minted them (T7.4) — no timer, no table.
Nothing in this package renders a "suggested rule" for anyone (§13-D6): making a
permission durable is an operator action taken outside the product. What the
boundary withholds is the configuration's identity — ``rule_source``'s file and
line; while a rule's ``note`` and the engine's ``grant_pattern`` exist precisely to
be read by whoever the decision stopped.

Landing order inside the package:

* :mod:`app.permissions.rules` (T7.1) — the pattern grammar and the matcher:
  a stdlib-only leaf, importable by ``app.config.schema`` so a malformed
  rule is refused at load time on every path (bootstrap, reload,
  config-check).
* :mod:`app.permissions.types` (T7.1) — the same engine in the config
  vocabulary: rule refs (provenance from ``ConfigSnapshot.rule_origins``),
  per-call :class:`~app.permissions.types.RuleEvaluation`. Pure functions of
  a snapshot; user/thread-invisibility is the precondition for T7.3's
  isolation acceptance.
* :mod:`app.permissions.modes` (T7.2) — mode presets + tool attribute
  synthesis: what answers a call the rules stayed silent on, plus the plan
  floor and the ``policy.disallow_bypass`` refusal.
* ``engine.py`` (T7.3) — the ``ToolGate`` implementation the dispatcher seam
  (``app.tools.dispatcher``, T6.2) already tolerates as ``None``.
* :mod:`app.permissions.grants` (T7.4) — the in-process session-grant
  store: ``(user, thread, pattern)`` remembered under one snapshot
  generation, matched with the rule grammar so the two authorization shapes
  cannot drift. Mechanism only: which ask is downgradable, and which pattern
  is offerable, is the engine's call. Nothing in this package imports
  ``app.db`` for it (a guard case pins that), which is what "no
  runtime-written rule" actually means.

The import direction mirrors the tool layer's: permissions reads config and
the wire vocabulary, and the runtime reads permissions. ``app.tools`` must
never import this package — the gate is injected (pinned by the AST guard in
``tests/unit/test_tools_registry.py``), because a tool layer that could
consult its own gate could also consult it wrongly.
"""
