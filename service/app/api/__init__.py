"""HTTP surface (FastAPI routers), assembled into the app in T5.2.

Everything here reads the :class:`~app.config.snapshot.ConfigStore` — and
never writes anything (invariant #7: config changes only happen in files,
reviewed and reloaded via SIGHUP; see :mod:`app.config.reload`).

Auth landed with T3.2: :mod:`app.api.auth` holds the `/auth/*` routes, and
:class:`app.auth.deps.SessionAuthMiddleware` is the gate in front of every other
route (its exemption list is §7's, and handlers take the principal via
``AuthedPrincipal``/``AuthedSession``). CSRF arrives with T3.4, inserted after the
session gate — so an unauthenticated non-safe request is the gate's 401, never
CSRF's 403 (§8.3's order, asserted per route family).

Assembly is :func:`app.main._build_asgi`, which mounts every router under
``/api/v1``; each module declares its full paths on a bare ``APIRouter`` (no
``prefix=``) so the prefix exists in exactly one place, and FastAPI's rule that a
route's prefix and path may not both be empty stays irrelevant. Tests boot the real
app (:func:`app.main.create_app`) and inject collaborators through
``env``/``environ``/``client_factory``; the standalone-app pattern survives for the
one case the real graph cannot express — a collaborator that must *misreport* on
purpose, since :class:`app.main.Runtime` is frozen by design.
"""
