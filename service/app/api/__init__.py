"""HTTP surface (FastAPI routers), assembled into the app in T5.2.

Everything here reads the :class:`~app.config.snapshot.ConfigStore` — and
never writes anything (invariant #7: config changes only happen in files,
reviewed and reloaded via SIGHUP; see :mod:`app.config.reload`).

Auth landed with T3.2: :mod:`app.api.auth` holds the `/auth/*` routes, and
:class:`app.auth.deps.SessionAuthMiddleware` is the gate in front of every
other route (its exemption list is §7's, and handlers take the principal via
``AuthedPrincipal``/``AuthedSession``). CSRF arrives with T3.4, inserted after
the session gate. Routers are assembled by the T5.2 lifespan; until that
exists each module is tested against a standalone app instance.
"""
