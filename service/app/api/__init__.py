"""HTTP surface (FastAPI routers), assembled into the app in T5.2.

Everything here reads the :class:`~app.config.snapshot.ConfigStore` — and
never writes anything (invariant #7: config changes only happen in files,
reviewed and reloaded via SIGHUP; see :mod:`app.config.reload`). Session
auth/CSRF middleware wraps these routers when T3 lands; until then they
are unit-tested against standalone app instances.
"""
