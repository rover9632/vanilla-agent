"""Authentication and multi-user identity (docs/plan.md M3, ADR-004).

Landing order for the milestone: :mod:`app.auth.passwords` (T3.1, password
hashing) -> :mod:`app.auth.sessions` + :mod:`app.auth.deps` (T3.2, cookie
session issue/resolve/slide/revoke, and the §7 exemption gate that *produces*
:class:`app.core.principal.Principal`) -> open registration + ops CLIs (T3.3)
-> CSRF and the two rate-limit buckets (T3.4). ``app.workspace.paths`` (T3.5)
is per-user storage, not auth, and lives under its own package. The HTTP
half of T3.2 is :mod:`app.api.auth` — routes in, service call out; this
package holds no FastAPI router and imports nothing from ``app.api``.

What is deliberately **not** here: any notion of a role or an admin. §8.2's
only privilege split is "HTTP surface: any registered user, own data only"
vs "shell surface: whoever has a terminal". A module in this package that
branches on "is this user privileged" is a design error, not a feature.

Dependency direction: this package may import ``app.core`` and ``app.db``
(the ``users``/``sessions`` rows are its own state); nothing in ``app.db``
imports back here.
"""
