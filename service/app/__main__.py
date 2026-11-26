"""Service-startup marker + ``python -m app`` runner (T5.2).

Two jobs, one file — and the *import* of this module must stay side-effect-free:

1. Sentinel for the ``Makefile``'s ``config-check`` target: the guard is
   ``python -c "import app.__main__"``, so importing cleanly (no uvicorn boot,
   no env load at import) flips config-check from SKIP to the real
   ``python -m app.config check``. Hence every heavy import lives *inside*
   :func:`main`, never at module scope.
2. ``python -m app`` runs the service via uvicorn against ``app.main:app`` —
   the convenience entry alongside the Makefile's ``dev`` target (which runs
   ``uvicorn app.main:app --reload`` directly). Bind address comes from
   ``LISTEN_ADDR`` (§8.11/T13.6's config-check gate reads the same var) so the
   declared listen surface and the actual one cannot drift; absent it, the
   loopback default is used.
"""

from __future__ import annotations

import os

#: Loopback default — a service nobody has explicitly exposed binds to
#: localhost, matching §8.11's "open registration is only safe behind
#: loopback or an explicit declaration".
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000


def _bind_from_listen_addr() -> tuple[str, int]:
    """Parse ``LISTEN_ADDR`` (``host:port`` / ``:port`` / ``host``) into a bind.

    Best-effort: a malformed value falls back to the loopback default rather
    than refusing to start — the authoritative validation of this variable is
    config-check's §8.11 gate, not the runner. Never echoes the value on error
    beyond what the operator already typed.
    """
    raw = os.environ.get("LISTEN_ADDR", "").strip()
    if not raw:
        return DEFAULT_HOST, DEFAULT_PORT
    host, sep, port = raw.rpartition(":")
    if not sep:
        return raw, DEFAULT_PORT
    try:
        return (host or DEFAULT_HOST), int(port)
    except ValueError:
        return DEFAULT_HOST, DEFAULT_PORT


def main(argv: list[str] | None = None) -> int:
    del argv  # the bind surface is env-declared, not flag-parsed (T13.6)
    import uvicorn  # heavy, side-effect-free at import: kept inside main()

    host, port = _bind_from_listen_addr()
    uvicorn.run("app.main:app", host=host, port=port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
