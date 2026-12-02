#!/usr/bin/env python3
"""Serve the real service against a scripted provider (docs/plan.md T5.4's dev loop).

The frontend's acceptance is "log in, send a message, watch the answer stream" — and every
UI milestone after it (T5.5 rendering, T6.8 tool cards, T8.5 approvals) needs that loop
again. Paying a provider to find out that a React key is wrong is the wrong trade, and the
seam already exists for this: :func:`app.main.build_runtime`'s ``client_factory`` (T5.2b)
swaps the model client and nothing else. What runs here is therefore the *real* lifespan,
the real session/CSRF middleware, the real turn loop, the real ``event_log`` rows and the
real SSE fan-out — only the model is a script.

Two consequences worth stating rather than discovering:

- **The bug surface is honest.** A streaming failure seen against this harness is a
  frontend, reducer, SSE or loop bug, because every layer under test is the production one.
  A `ScriptedModelClient` is what the Python tests already use for the same reason (§10).
- **No provider call is possible.** The key handed to the config snapshot is a fixed
  placeholder, overridden before `${env:}` expansion, so a checkout that *does* have a real
  key in `.env` still cannot spend from this process. Nothing here prints a credential.

Invocation (kept in one string so ``--help`` and the docstring cannot disagree):

    cd service && uv run python ../scripts/dev_fake_provider.py [--port 8000]
        [--data-dir DIR] [--answer TEXT] [--chunk-delay-s S] [--secure-cookie]

Pair it with the frontend via `make dev` (it starts both processes), or run this on :8000
and `npm --prefix web run dev` on :3000 — the Next rewrite in `web/next.config.ts` targets
:8000 by default.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ops

_ops.bootstrap()

import uvicorn

from app.agent.model import (
    ModelRequest,
    ScriptedModelClient,
    ScriptedTurn,
    Stop,
    StopReason,
    TextDelta,
    ToolCallDelta,
    UsageDelta,
)
from app.core.env import EnvError, EnvSettings, config_environ, load_env
from app.main import LazyApp, create_app
from app.workspace.paths import workspace_root

#: What the snapshot's `provider.api_key` expands to. Not a secret, not usable, and the
#: reason this process cannot reach a provider even by accident.
PLACEHOLDER_KEY = "scripted-provider-not-a-secret"

DEFAULT_ANSWER = (
    "Hello — this reply is scripted, so no provider was called and nothing was spent. "
    "Everything you are watching is real: the run row, the event log, the SSE frames and "
    "the reducer that assembled them."
)


#: The file a demo run reads. Relative to the workspace root (ADR-006: the same bytes the
#: container sees at ``/work``), and created on demand below so a scratch ``--data-dir``
#: still produces a card with real content in it.
DEMO_PATH = "notes/about.txt"
DEMO_CONTENT = (
    "vanilla-agent dev fixture.\n"
    "If you can read this in a tool card, the loop, the dispatcher, the audit row and "
    "the SSE frame all agreed.\n"
)


class Typing(ScriptedModelClient):
    """A client that answers *every* request with the same chunked reply.

    :class:`ScriptedModelClient` consumes its script and raises once it runs out, which is
    right for a test (a short script must not read as a model that stopped talking) and
    wrong for a dev server that must survive an arbitrary number of turns. So the script is
    queued per request instead: the reply is cut into word-sized deltas with a real delay
    between them, which is what makes streaming *visible* rather than instantaneous.

    The turn still ends in exactly one :class:`Stop` (§4's stream contract), and the
    ``UsageDelta`` is the absolute total for that request, not an increment.

    With ``tool_demo`` on (the default), the **first** request of each run asks for one
    ``read_file`` call and the reply after it is the text — so ``make dev FAKE_PROVIDER=1``
    shows T6.8's card without needing a real provider, an API key or a sandbox. Which is
    also the honest way to see the difference between the two refusal shapes: with
    ``SANDBOX_MODE=off`` a ``bash`` demo would answer ``sandbox_unavailable``, so this
    script picks a host-side tool and always produces a *success*.
    """

    def __init__(
        self,
        answer: str,
        chunk_delay_s: float,
        *,
        tool_demo: bool = True,
        data_dir: Path | None = None,
    ) -> None:
        super().__init__(delay_s=chunk_delay_s)
        self._answer = answer
        # `\S+\s*` keeps the spaces attached to the word before them: splitting on " "
        # would stream the reply with its whitespace removed, and the transcript would
        # disagree with the persisted row.
        self._chunks = re.findall(r"\S+\s*", answer) or [answer]
        self._tool_demo = tool_demo
        self._data_dir = data_dir
        self._awaiting_result = False

    async def stream(self, req: ModelRequest) -> Any:
        if self._tool_demo and not self._awaiting_result and self._can_call(req):
            self._awaiting_result = True
            self.queue(ScriptedTurn(self._call_events(req)))
            return await super().stream(req)
        # Answering, so the next run of this process gets its own call.
        self._awaiting_result = False
        events: list[Any] = [TextDelta(chunk) for chunk in self._chunks]
        events.append(
            UsageDelta(
                input_tokens=len(req.messages),
                output_tokens=len(self._chunks),
            )
        )
        events.append(Stop(StopReason.STOP))
        self.queue(ScriptedTurn(tuple(events)))
        return await super().stream(req)

    def _can_call(self, req: ModelRequest) -> bool:
        """Only ask for a tool the request actually offered.

        ``tools.yaml`` decides that, so a deployment that switched ``read_file`` off sees
        the plain text reply rather than a card that fails with ``disabled_tool`` — the
        dev server should demonstrate the wired path, not invent a configuration error.
        """
        return any(tool.name == "read_file" for tool in req.tools)

    def _call_events(self, req: ModelRequest) -> tuple[Any, ...]:
        self._seed_workspace()
        arguments = json.dumps({"path": DEMO_PATH})
        # Arguments in two fragments, deliberately: one fragment would exercise the easy
        # path and never show what ``tool_call.args_delta`` is for.
        half = len(arguments) // 2
        return (
            ToolCallDelta(index=0, call_id="call_dev_1", name="read_file"),
            ToolCallDelta(index=0, arguments_delta=arguments[:half]),
            ToolCallDelta(index=0, arguments_delta=arguments[half:]),
            UsageDelta(input_tokens=len(req.messages), output_tokens=1),
            Stop(StopReason.TOOL_CALLS),
        )

    def _seed_workspace(self) -> None:
        """Make sure the file exists, so the card shows content rather than a refusal.

        Written through the same layout helper the assembler uses (never a guessed path),
        and the user is taken from the request's own workspace context rather than from an
        assumption about who is signed in. Best-effort: a dev server that cannot write its
        own data dir should still stream a card, just one that reads ``handler_error``.
        """
        if self._data_dir is None:
            return
        try:
            # The dev server runs one user at a time in practice; the first user row is
            # the one whose workspace the browser is looking at.
            database = self._data_dir / "vanilla.db"
            if not database.exists():
                return
            with sqlite3.connect(database) as conn:
                row = conn.execute(
                    "SELECT id FROM users ORDER BY rowid LIMIT 1"
                ).fetchone()
            if row is None:
                return
            root = workspace_root(self._data_dir, str(row[0]))
            (root / "notes").mkdir(parents=True, exist_ok=True)
            target = root / DEMO_PATH
            if not target.exists():
                target.write_text(DEMO_CONTENT, encoding="utf-8")
        except Exception as exc:  # noqa: BLE001 - a dev convenience, never a failure
            print(f"dev_fake_provider: could not seed the workspace: {exc}", flush=True)


def resolve_env(args: argparse.Namespace) -> EnvSettings:
    """The deployment env, with the three dev-loop overrides applied at construction.

    Built by *re-validating* rather than copying: ``data_dir`` → ``database_path`` is
    derived in :class:`EnvSettings`' before-validator, so a `model_copy` of the data dir
    would leave the database pointing at the old one.

    ``load_env`` may legitimately fail here (a fresh checkout has no ``.env``); that is the
    case this script exists to serve, so it falls back to a whole-default settings object
    with the placeholder key.
    """
    overrides: dict[str, Any] = {
        "openai_api_key": PLACEHOLDER_KEY,
        # §8.1's `Secure` flag means "never send this over plaintext http". A local dev
        # server is http, so the default here is off — otherwise login would set a cookie
        # the browser never returns, and every later call would be a 401 with no clue why.
        "session_cookie_secure": args.secure_cookie,
        # §8.7's trust gate refuses a `config/` the service account owns, which is exactly
        # what a git checkout is. The dev switch demotes that to a warning, as documented.
        "config_allow_local": True,
    }
    if args.data_dir is not None:
        overrides["data_dir"] = args.data_dir
    try:
        values = load_env().model_dump()
    except EnvError:
        values = {}
    if args.data_dir is not None:
        # The derivation only happens when the key is *absent* from the input
        # (`_resolve_path_defaults` honors an explicit DATABASE_PATH), and `model_dump`
        # always carries one — so without this removal a scratch `--data-dir` would move
        # every other artifact and quietly keep writing the deployment's real database.
        values.pop("database_path", None)
    return EnvSettings(**{**values, **overrides})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the service with a scripted provider (no real calls, no spend).",
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="bind address (default loopback)"
    )
    parser.add_argument(
        "--port", type=int, default=8000, help="bind port (default 8000)"
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="runtime data dir (default: the deployment's, i.e. ./data) — point it at a "
        "scratch directory to verify the UI against an empty database",
    )
    parser.add_argument(
        "--answer", default=DEFAULT_ANSWER, help="text the fake model replies with"
    )
    parser.add_argument(
        "--chunk-delay-s",
        type=float,
        default=0.06,
        help="pause between streamed deltas; 0 makes the reply arrive in one frame",
    )
    parser.add_argument(
        "--no-tool-demo",
        action="store_true",
        help="answer directly instead of making one read_file call first (T6.8's card)",
    )
    parser.add_argument(
        "--secure-cookie",
        action="store_true",
        help="mark the session cookie Secure (only correct behind https)",
    )
    args = parser.parse_args(argv)

    env = resolve_env(args)
    environ = {**config_environ(), "OPENAI_API_KEY": PLACEHOLDER_KEY}

    def factory(_config: Any) -> Typing:
        return Typing(
            args.answer,
            args.chunk_delay_s,
            tool_demo=not args.no_tool_demo,
            data_dir=env.data_dir,
        )

    app = LazyApp(lambda: create_app(env=env, environ=environ, client_factory=factory))
    print(
        "dev_fake_provider: scripted provider, no provider call is possible\n"
        f"  data dir   {env.data_dir}\n"
        f"  listening  http://{args.host}:{args.port}  (API prefix /api/v1)\n"
        "  frontend   http://127.0.0.1:3000  (next dev, proxies /api/v1 here)\n"
        f"  tools      {'first turn calls read_file (T6.8 card); --no-tool-demo to stop' if not args.no_tool_demo else 'off (--no-tool-demo)'}"
        f"\n  sandbox    SANDBOX_MODE={env.sandbox_mode}"
        + (
            "  ← glob/grep/bash will answer 'no sandbox is wired'"
            if env.sandbox_mode == "off"
            else ""
        ),
        flush=True,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
