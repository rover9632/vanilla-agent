"""One shell command, run in the workspace's container (docs/plan.md T6.6).

``bash`` is the most capable tool in the build and the one that needs the most
apology: it executes whatever the model writes, so everything here exists to keep
that execution inside the boundary ADR-005 describes and to keep the *answer*
something the model can act on:

* **argv, never a host shell.** The command is handed to ``bash`` *inside* the
  container (``bash --norc --noprofile -c <script>``), and the docker exec path passes
  argv verbatim — the service process never spawns anything (the tools-layer guard
  would reject the import that made it possible).
* **env purification.** Only :data:`~app.tools.builtin._exec.SANDBOX_TOOL_ENV` is
  offered, and the sandbox keeps its own allowlist anyway: provider credentials live
  in the snapshot and must never appear in a container environment (§8.6).
* **two timeouts, and the inner one wins.** The container-side ``timeout(1)`` kills
  the process group; the dispatcher's per-call budget only catches a wedged transport.
  ``bash.hard_timeout_s`` is the operator's ceiling, and the model's own ``timeout``
  argument can only shorten it.
* **cwd persistence without a live shell.** The container is long-lived but every
  ``exec`` starts a new process, so a ``cd`` would be forgotten. The command is wrapped
  with an ``EXIT`` trap that prints the shell's final directory behind a
  per-call-random marker, and the result is stored per **thread**
  (:class:`ShellSessions`) — in-process only, like M7's session grants: a lost ``cd``
  costs one command, while a durable cwd nobody re-validated would mean a run
  continuing from a directory that may no longer exist.
* **network failures explained**, per network mode (§13-D8). Under the default
  ``none`` profile "could not resolve host" is the configuration *working*, and a
  Python traceback saying so is the worst possible answer: the model reads a stack
  trace and tries again. The traceback is folded to its last line and the mode's own
  sentence is appended.

The workspace is the container's ``/work`` (ADR-006), so a file this command writes is
readable by ``read_file`` on the next call — that identity is the reason the shell is
useful at all, and the reason its ``cwd`` is proven contained on the host first.
"""

from __future__ import annotations

import hashlib
import os
import shlex
from collections import OrderedDict
from collections.abc import Mapping
from typing import Annotated, Any, Final

from pydantic import BaseModel, Field

from app.config.schema import NetworkMode
from app.tools.base import (
    TOOL_ARGS_MODEL_CONFIG,
    ToolContext,
    ToolKind,
    ToolResult,
    ToolSpec,
)
from app.tools.builtin import _exec
from app.tools.builtin._exec import (
    SANDBOX_TOOL_ENV,
    WORK_PATH,
    SandboxFault,
    bounded,
    fold_traceback,
    inner_timeout,
    inside_path,
    shell_exit_note,
)
from app.workspace.paths import InvalidPathError, WorkspacePathError

__all__ = ["SESSIONS", "SHELL_TOOL_SPECS", "bash"]

#: The default ceiling when ``tools.yaml`` names no ``bash.hard_timeout_s``. Matches
#: the schema default so a build without the field is not silently unlimited.
DEFAULT_HARD_TIMEOUT_S: Final = 300.0

#: Longest command the tool accepts. A larger one belongs in a file the shell then
#: runs — an unreadable 200 KB one-liner is not a command, it is a script.
MAX_COMMAND_CHARS: Final = 64_000

#: How many thread shells keep a remembered ``cwd``. Eviction costs a redo, not
#: correctness; unbounded per-registered-user state would not.
MAX_SESSIONS: Final = 512

_SESSION_KEY = tuple[str, str]


class BashArgs(BaseModel):
    model_config = TOOL_ARGS_MODEL_CONFIG

    command: Annotated[str, Field(min_length=1, max_length=MAX_COMMAND_CHARS)] = Field(
        description="shell script run by bash inside the workspace container"
    )
    cwd: Annotated[str, Field(max_length=4096)] | None = Field(
        default=None,
        description="workspace-relative working directory (default: where the last "
        "command in this thread left off)",
    )
    timeout: Annotated[int, Field(ge=1, le=3600)] | None = Field(
        default=None,
        description="kill the command after this many seconds (the configured "
        "bash.hard_timeout_s is the ceiling; shorter only)",
    )


class ShellSessions:
    """Remembered working directory per ``(user, thread)`` — process-local.

    Three deliberate limits, each cheaper than the alternative:

    * keyed by thread, not run: "keep going where I left off" is what makes a
      multi-run thread usable, and a run boundary silently resetting ``cd`` would
      show up as a tool that disagrees with itself;
    * in memory only: ADR-012's rule that an *effect* is not persisted. A restart
      starts at ``/work``, which is honest — the container may not even be the same
      process's anymore;
    * LRU-evicted at :data:`MAX_SESSIONS`: open registration means a state dict
      without a bound is a memory leak with a login endpoint attached.
    """

    def __init__(self, *, max_entries: int = MAX_SESSIONS) -> None:
        self._max = max(1, max_entries)
        self._cwd: OrderedDict[_SESSION_KEY, str] = OrderedDict()

    def cwd(self, key: _SESSION_KEY) -> str:
        """The remembered directory (``""`` = the workspace root)."""
        found = self._cwd.get(key)
        if found is None:
            return ""
        self._cwd.move_to_end(key)
        return found

    def remember(self, key: _SESSION_KEY, cwd: str) -> None:
        self._cwd[key] = cwd
        self._cwd.move_to_end(key)
        while len(self._cwd) > self._max:
            self._cwd.popitem(last=False)

    def forget(self, key: _SESSION_KEY) -> bool:
        """Drop one thread's state (a thread being cleaned up)."""
        return self._cwd.pop(key, None) is not None

    def clear(self) -> None:
        self._cwd.clear()

    def __len__(self) -> int:
        return len(self._cwd)


#: The one instance for this process. Tests call :meth:`ShellSessions.clear`.
SESSIONS = ShellSessions()


def _key(ctx: ToolContext) -> _SESSION_KEY:
    return (str(ctx.principal.user_id), ctx.thread_id)


# ---------------------------------------------------------------------------
# the handler
# ---------------------------------------------------------------------------


async def bash(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    command: str = args["command"]
    try:
        return await _run(ctx, args, command)
    except SandboxFault as fault:
        return ToolResult.error(fault.message, code=fault.code)
    except WorkspacePathError as exc:
        return ToolResult.error(_path_refusal(exc))


async def _run(ctx: ToolContext, args: Mapping[str, Any], command: str) -> ToolResult:
    key = _key(ctx)
    requested = args.get("cwd")
    # An explicit cwd wins over the remembered one, and is checked for existence:
    # "cd into a directory that is not there" has to be answered by this tool rather
    # than by a `docker exec -w` daemon error the model cannot read. A *remembered*
    # directory is not re-checked — the command that created it may also have removed
    # it, and that case is the seam's to report.
    rel = inside_path(ctx.workspace, requested if requested else SESSIONS.cwd(key))
    if requested and not _dir_exists(ctx, rel):
        return ToolResult.error(
            f"there is no directory {requested!r} in the workspace, so the command "
            "was not run. list_dir shows what is there."
        )

    ceiling = _hard_timeout(ctx)
    wanted = float(args["timeout"]) if args.get("timeout") else ceiling
    effective = min(ctx.limits.timeout_s, ceiling, wanted)
    timeout_s = inner_timeout(effective, None)

    argv, marker = compose_command(ctx, command)
    result = await _exec.run(
        ctx,
        argv,
        cwd=rel or None,
        env=SANDBOX_TOOL_ENV,
        timeout_s=timeout_s,
    )

    stdout, remembered = _split_cwd_trailer(result.stdout, marker)
    notes: list[str] = []
    if remembered is not None:
        # A missing trailer means the script never reached the trap (a parse error
        # kills the whole `-c` string) — nothing ran, so the remembered directory
        # stands, which is the honest answer rather than a guessed one.
        inside = _relative_work_path(remembered)
        if inside is None:
            SESSIONS.remember(key, "")
            notes.append(
                f"the shell moved outside the workspace (``{remembered}``); the next "
                f"command starts again at ``{WORK_PATH}`` — outside paths are not "
                "reachable from the file tools"
            )
        elif inside != rel:
            SESSIONS.remember(key, inside)
            notes.append(f"cwd is now ``{inside or '.'}``")

    return _compose(ctx, result, stdout=stdout, budget_s=effective, notes=notes)


def _compose(
    ctx: ToolContext,
    result: Any,
    *,
    stdout: str,
    budget_s: float,
    notes: list[str],
) -> ToolResult:
    """One answer: what it printed, what it said on stderr, and what it means.

    Order matters for the model's next move: output first (the thing it asked for),
    stderr second (what went wrong), then the notes that change how both are read.
    """
    stderr = (result.stderr or "").rstrip("\n")
    failure = _exec.classify_network(f"{stdout}\n{stderr}")
    if failure is not None:
        stdout, _frames = fold_traceback(stdout)
        stderr, _ = fold_traceback(stderr)
        notes = [*notes, _exec.network_note(network_mode(ctx), failure)]

    parts = [stdout.rstrip("\n")] if stdout.strip() else []
    if stderr.strip():
        parts.append(f"[stderr]\n{stderr}")
    if result.timed_out or result.exit_code != 0:
        # The *asked-for* bound is what the model reasons about; the container-side
        # kill happens marginally earlier on purpose (_exec.INNER_TIMEOUT_MARGIN_S).
        exit_note = shell_exit_note(result.exit_code, result.timed_out, budget_s)
        if exit_note:
            parts.append(f"[{exit_note}]")
    if not parts:
        parts.append("(no output)")

    body = "\n".join(parts)
    kept, cut = bounded(body, budget=ctx.limits.max_result_bytes)
    tail = [*notes, *cut]
    if tail:
        kept = f"{kept}\n… [{' ; '.join(tail)}]"
    return ToolResult(
        ok=result.exit_code == 0 and not result.timed_out,
        content=kept,
        metadata={"exit_code": result.exit_code},
    )


# ---------------------------------------------------------------------------
# the pieces, separately testable
# ---------------------------------------------------------------------------


def cwd_marker(ctx: ToolContext) -> str:
    """The per-call trailer token: deterministic, and not guessable from a transcript.

    Random-per-call would block the obvious spoof (a command printing the marker to
    steer the session's directory), but it also makes the argv un-stubbable — a test
    could not name the command it is asserting on. Deriving it from the run and call
    ids keeps both properties: the ids never reach the model, and
    :func:`compose_command` gives a caller the exact argv.
    """
    seed = f"{ctx.run_id}:{ctx.call_id}".encode()
    return f"__vanilla_cwd_{hashlib.sha256(seed).hexdigest()[:12]}__"


def compose_command(ctx: ToolContext, command: str) -> tuple[list[str], str]:
    """``(argv, marker)`` for one shell call.

    The ``EXIT`` trap runs on every exit path — including an ``exit`` inside the
    command — so a ``cd`` that happened there is still reported. A *parse* error means
    the trap never ran, but then no line of the command executed either, so the
    remembered directory correctly stands.
    """
    marker = cwd_marker(ctx)
    printer = f"printf '\n{marker}%s\n' \"$(pwd -P)\""
    script = f"trap {shlex.quote(printer)} EXIT\n{command}\n"
    return ["bash", "--norc", "--noprofile", "-c", script], marker


def _split_cwd_trailer(stdout: str, marker: str) -> tuple[str, str | None]:
    """Strip the ``EXIT``-trap line and return the directory it reported.

    The marker carries per-call randomness, so a command that prints something
    *looking* like a trailer cannot be mistaken for one — parsing the last match of a
    fixed string would otherwise let ``echo`` decide the session's working directory,
    which is a privilege the command output must not have.
    """
    index = stdout.rfind(f"\n{marker}")
    cut = index + 1 if index >= 0 else (0 if stdout.startswith(marker) else -1)
    if cut < 0:
        return stdout, None
    reported, _, rest = stdout[cut + len(marker) :].partition("\n")
    return stdout[:cut] + rest, reported.strip() or None


def _relative_work_path(container_path: str) -> str | None:
    """``/work/sub`` -> ``sub``; anything outside ``/work`` -> ``None``."""
    clean = container_path.rstrip("/")
    if clean == WORK_PATH:
        return ""
    prefix = f"{WORK_PATH}/"
    return clean[len(prefix) :] if clean.startswith(prefix) else None


def _dir_exists(ctx: ToolContext, rel: str) -> bool:
    """Does the working directory exist? Checked on the host.

    ``rel`` arrives already proven contained and normalized by
    :func:`~app.tools.builtin._exec.inside_path`, so this is only an ``isdir`` —
    and it beats letting ``docker exec -w`` fail on a missing workdir with a daemon
    error the model cannot read. The host check is not a guess about the container:
    it is the same directory (ADR-006).
    """
    root = os.path.realpath(ctx.workspace.root)
    return os.path.isdir(os.path.join(root, rel) if rel else root)


def _hard_timeout(ctx: ToolContext) -> float:
    """``tools.yaml``'s ``bash.hard_timeout_s``, by name (T6.1's knob rule).

    Read through ``getattr`` chains because the tool must not assume the catalog it
    was assembled against has the field: an older generation falls back to the schema
    default rather than raising mid-run.
    """
    entry = getattr(ctx.snapshot.tools.tools, "bash", None)
    value = getattr(entry, "hard_timeout_s", None)
    return float(value) if isinstance(value, (int, float)) else DEFAULT_HARD_TIMEOUT_S


def network_mode(ctx: ToolContext) -> NetworkMode:
    """This run's network profile (invariant #6: the snapshot, not the live one)."""
    sandbox = getattr(ctx.snapshot.settings, "sandbox", None)
    return NetworkMode(str(getattr(sandbox, "network_mode", NetworkMode.NONE.value)))


def _path_refusal(exc: WorkspacePathError) -> str:
    named = repr(exc.relative) if exc.relative else "that path"
    if isinstance(exc, InvalidPathError):
        return (
            f"{named} is not a usable working directory ({exc}). cwd is relative to "
            f"the workspace root — e.g. ``src``, not ``{WORK_PATH}/src`` (that is the "
            "container's spelling) and not ``/tmp``."
        )
    return (
        f"{named} resolves outside the workspace, so the command was not run. The "
        f"shell can only start inside the workspace (``{WORK_PATH}`` is its root)."
    )


# ---------------------------------------------------------------------------
# the spec
# ---------------------------------------------------------------------------


def _command_target(args: Mapping[str, Any]) -> str | None:
    """The command string — which is what ``config/permissions.yaml``'s shipped
    ``bash(git *)`` / ``bash(rm -rf *)`` patterns already name (ADR-009)."""
    value = args.get("command")
    return value.strip() if isinstance(value, str) and value.strip() else None


SHELL_TOOL_SPECS: Final[tuple[ToolSpec, ...]] = (
    ToolSpec.builtin(
        "bash",
        "Run one bash command inside the workspace container, where the working "
        "directory persists across calls in this thread. The workspace is mounted at "
        "/work and is the same tree read_file/write_file/edit_file use, so a command "
        "can build what a file tool wrote. There is no network by default "
        "(network_mode: none), so package installs and fetches fail by design — the "
        "image already contains bash, coreutils, git, rg, fd, find, jq and python3. "
        "The answer carries stdout, then [stderr], then why it failed; a non-zero "
        "exit is reported, not hidden. Prefer the file tools for reading and editing: "
        "they are cheaper and their output is structured.",
        BashArgs,
        ToolKind.EXEC,
        handler=bash,
        destructive=True,
        concurrency_safe=False,
        permission_target=_command_target,
    ),
)
