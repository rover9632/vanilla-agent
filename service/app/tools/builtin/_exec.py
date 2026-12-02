"""The in-container execution face shared by the sandbox tools (T6.6).

``glob``/``grep``/``bash`` are the three builtin tools whose work happens *inside*
the per-workspace container, so they share four things that this module owns once:

* **getting at the sandbox without importing it.** The tools-layer guard bans
  ``app.tools -> app.sandbox`` (execution belongs to the sandbox, argument to the
  tool), so the seam is read structurally (:class:`SandboxLike`) and the errors it
  raises are recognized by class name. That is not laziness: it is the price of a
  layering rule worth keeping, and the price is paid here rather than three times.
* **proving a search/shell path stays inside the workspace** before it is handed to
  a container — the same bytes are visible on both sides (ADR-006), so the host-side
  check in :mod:`app.workspace.paths` *is* the check, and a container-side
  ``/work/..`` can never be reached by accident.
* **turning a seam refusal into a sentence.** No sandbox wired, capacity full,
  daemon gone: each becomes model-readable text naming what to do, never a
  traceback and never a host path.
* **explaining network failures**, which is the part T6.6's acceptance gate is
  really about (§13-D8): under the default ``none`` profile "cannot resolve host"
  is *expected behavior*, and a model that is handed a raw traceback will spend
  its turns guessing. The wording differs per network mode because the three modes
  make the same symptom mean three different things.

Nothing here runs a process. ``argv`` is passed to the sandbox verbatim — the
container's ``exec`` never goes through a shell (T6.4), which is why a pattern or a
filename that starts with ``-`` is safe once it sits behind ``--``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, Protocol

from app.config.schema import NetworkMode
from app.tools.base import (
    ToolContext,
    ToolContractError,
    ToolFailure,
    truncate_text,
)
from app.workspace.paths import WorkspacePaths

#: The workspace's mount point inside the container (docs/sandbox.md §5). A second
#: copy of ``app.sandbox.docker.CONTAINER_WORKDIR`` on purpose: importing that would
#: open the edge the layering guard exists to close, and this string is a fact about
#: the image, asserted by the docker suite rather than trusted.
WORK_PATH: Final = "/work"

#: Env the tools pass in. The sandbox drops everything outside its own allowlist
#: (``LANG``/``LC_ALL``/``TZ``/``TERM``), so this cannot become a way to smuggle
#: ``PATH`` or a credential — and ``TERM=dumb`` keeps programs from emitting cursor
#: escapes into a transcript.
SANDBOX_TOOL_ENV: Final[Mapping[str, str]] = {"TERM": "dumb"}

#: Seconds left between the container-side ``timeout(1)`` and the dispatcher's own
#: per-tool timeout (T6.2). The inner kill is the one that actually frees container
#: resources, so it must win the race: if both fire together, the outer cancels the
#: client and the result — including ``timed_out`` — is lost.
INNER_TIMEOUT_MARGIN_S: Final = 1.0

#: Hard floor for an inner timeout, so a tiny dispatcher budget still leaves the
#: container a chance to run and report.
MIN_INNER_TIMEOUT_S: Final = 0.5

#: Where the search tools stop, no matter what the model asked for: a runaway
#: ``**/*`` over a large tree must not arrive as one multi-megabyte string.
HARD_MAX_RESULTS: Final = 20_000

#: Bytes of headroom kept for the notes that explain a cut (same idea as
#: ``fs.NOTE_RESERVE_BYTES``).
NOTE_RESERVE_BYTES: Final = 256


class SandboxFault(Exception):
    """A sandbox-side refusal already phrased for the model.

    The structural twin of ``fs._Fault``: never an ``AppError`` (a tool failure is a
    fact inside a run, not an HTTP response) and never allowed to escape a handler —
    each tool's ``_answer`` turns it into ``ToolResult.error``.
    """

    #: Declared rather than left to inference: :data:`ToolFailure` is a ``Literal``, and
    #: an attribute assigned in ``__init__`` is inferred as its base ``str``, which would
    #: make ``ToolResult.error(..., code=fault.code)`` a type error for carrying a
    #: published code into a field that only accepts published codes.
    code: ToolFailure

    def __init__(self, message: str, code: ToolFailure) -> None:
        super().__init__(message)
        self.message = message
        #: The published failure code for this refusal, carried through to
        #: ``ToolResult.code`` by each tool's ``_answer``. A *structural* refusal
        #: gets one because only the handler knows it happened: to the dispatcher
        #: "no sandbox in this deployment" and "the search found nothing" both look
        #: like ``ok=False``, and the first is an operator problem while the second
        #: is an answer.
        self.code = code


class ExecOutcome(Protocol):
    """What a sandbox ``exec`` hands back (structurally ``sandbox.ExecResult``).

    Typed as a protocol because the real class lives in the layer this package may
    not import; the four fields are the contract tools read, and the docker suite
    asserts a real implementation satisfies it.
    """

    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool


class SandboxLike(Protocol):
    """Structural ``app.sandbox.base.Sandbox`` (see the module docstring)."""

    async def ensure(self, ws: WorkspacePaths) -> Any: ...

    async def exec(
        self,
        ws: WorkspacePaths,
        *,
        argv: Sequence[str],
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float | None = None,
    ) -> ExecOutcome: ...

    async def release(self, ws: WorkspacePaths) -> None: ...


# ---------------------------------------------------------------------------
# reaching the sandbox
# ---------------------------------------------------------------------------


def sandbox_of(ctx: ToolContext) -> SandboxLike:
    """The sandbox this call may execute in, or a refusal / a contract error.

    Two very different answers, and telling them apart matters:

    * ``ctx.sandbox is None`` — a deployment with no execution substrate
      (``SANDBOX_MODE=off``, or ``auto`` after a failed probe; T6.8). That is
      a *configuration* fact, so it is reported to the model rather than raised, and
      there is deliberately **no host-side fallback**: a search that quietly changed
      engines would report a different result set depending on where it ran, and
      "why did my grep miss that file" would be unanswerable.
    * a ``ctx.sandbox`` that is not sandbox-shaped — our wiring bug, so a
      :class:`~app.tools.base.ToolContractError`: the dispatcher stamps the row and
      re-raises, because a bug that becomes a tool result is a bug nobody hears
      about.
    """
    obj = ctx.sandbox
    if obj is None:
        raise SandboxFault(
            "this build has no sandbox wired (no DockerSandbox), so the call was "
            "not run and there is deliberately no host-side fallback. The file "
            "tools still work — use read_file/list_dir for what they cover.",
            "sandbox_unavailable",
        )
    if not (hasattr(obj, "ensure") and hasattr(obj, "exec")):
        raise ToolContractError(
            f"ctx.sandbox is {type(obj).__name__}, which has no ensure()/exec() — "
            "the assembly passed something that is not a Sandbox"
        )
    return obj  # type: ignore[return-value]


async def run(
    ctx: ToolContext,
    argv: Sequence[str],
    *,
    cwd: str | None = None,
    timeout_s: float | None = None,
    env: Mapping[str, str] | None = None,
) -> ExecOutcome:
    """``ensure`` then ``exec``, translating every seam failure into text.

    ``ensure`` on every call is deliberate and cheap: it is idempotent, returns from
    an in-memory table when the container is live (docs/sandbox.md §5), and it is
    where the capacity gate lives — so a full fleet answers "at capacity" instead of
    silently wedging the call.
    """
    sandbox = sandbox_of(ctx)
    try:
        await sandbox.ensure(ctx.workspace)
        return await sandbox.exec(
            ctx.workspace,
            argv=list(argv),
            cwd=cwd,
            env=env,
            timeout_s=timeout_s,
        )
    except RuntimeError as exc:
        # ``SandboxError`` and its subclasses (capacity, daemon) — recognized by
        # name because importing them would open the banned edge.
        text, code = _seam_refusal(exc)
        raise SandboxFault(text, code) from exc
    except OSError as exc:
        raise SandboxFault(
            f"the sandbox could not be reached ({type(exc).__name__}: "
            f"{exc.strerror or 'no detail'}). This deployment runs commands through "
            "the docker CLI; if it is missing or the daemon is down, only the "
            "host-side file tools are available.",
            "sandbox_daemon",
        ) from exc


def _seam_refusal(exc: BaseException) -> tuple[str, ToolFailure]:
    """Model-facing text *and* failure code for a seam that refused.

    The code comes from the exception's class name for the same reason the text
    does: importing ``app.sandbox`` to use ``isinstance`` would open the banned
    edge, so the classification travels by name and is asserted by the docker suite.
    """
    name = type(exc).__name__
    if name == "SandboxCapacityError":
        return (
            (
                "the sandbox is at capacity: every live container slot is taken "
                "(`settings.sandbox.max_live_containers`), so this command was not "
                "started. Retry in a moment — idle containers are reclaimed "
                "automatically."
            ),
            "sandbox_capacity",
        )
    detail = first_line(str(exc))
    if name == "SandboxDaemonError":
        return (
            "the container runtime refused the command"
            + (f": {detail}" if detail else "")
            + ". Nothing was executed; this is an infrastructure failure, not a "
            "problem with the command.",
            "sandbox_daemon",
        )
    return (
        "the sandbox refused the call" + (f": {detail}" if detail else "") + ".",
        "sandbox_daemon",
    )


def first_line(text: str, limit: int = 200) -> str:
    """One bounded line of a seam message.

    The docker layer already redacts and truncates its own diagnostics; this keeps a
    multi-line docker error from becoming a wall of text in a transcript that is
    re-sent every turn.
    """
    line = text.strip().split("\n", 1)[0].strip()
    return line[:limit]


# ---------------------------------------------------------------------------
# paths: prove containment on the host, then speak container-relative
# ---------------------------------------------------------------------------


def inside_path(ws: WorkspacePaths, rel: str | None) -> str:
    """A workspace-relative POSIX path, proven contained, or ``""`` for the root.

    Two jobs in one call: the containment proof (host-side, on the same bytes the
    container sees — ADR-006), and normalization to the spelling the container
    understands. Normalizing *after* resolving is what makes a ``..`` harmless: the
    resolved path is inside, so the result cannot contain one.
    """
    candidate = (rel or "").strip()
    if candidate in ("", ".", "./"):
        return ""
    target = ws.resolve(candidate, include_root=True)
    root = Path(os.path.realpath(ws.root))
    relative = os.path.relpath(target, root).replace(os.sep, "/")
    return "" if relative == "." else relative


def strip_dot_prefix(line: str) -> str:
    """``./a.py`` -> ``a.py``.

    ``rg``/``fd`` prefix a relative search root with ``./``; the model's vocabulary
    (and every other tool's) is the bare workspace-relative path, and two spellings
    of one path is exactly the sort of drift that costs a turn to reconcile.
    """
    return line.removeprefix("./")


# ---------------------------------------------------------------------------
# network failures: the same symptom, three different meanings
# ---------------------------------------------------------------------------

NetworkKind = Literal["dns", "unreachable", "host", "connect_timeout"]

#: Fingerprints of "the sandbox has no network", by kind. Matched case-insensitively
#: against combined stdout+stderr, because the message is whatever the program
#: inside decided to print (glibc, python, git, curl all phrase it differently).
_NETWORK_PATTERNS: Final[tuple[tuple[NetworkKind, tuple[str, ...]], ...]] = (
    (
        "dns",
        (
            "temporary failure in name resolution",
            "name or service not known",
            "could not resolve host",
            "could not resolve hostname",
            "nodename nor servname provided",
            "eai_again",
            "getaddrinfo failed",
            "nameresolutionerror",
            "temporary failure in dns",
        ),
    ),
    ("unreachable", ("network is unreachable", "enetunreach")),
    ("host", ("no route to host", "ehostunreach")),
    (
        "connect_timeout",
        (
            "[errno 110] connection timed out",
            "errno 110",
            "connection timed out",
        ),
    ),
)


@dataclass(frozen=True)
class NetworkFailure:
    """One recognized network-shaped failure, with the line that proved it."""

    kind: NetworkKind
    evidence: str


def classify_network(text: str) -> NetworkFailure | None:
    """Does *text* look like a network failure? ``None`` when it does not.

    Checked in the order of :data:`_NETWORK_PATTERNS`, and the first matching line
    is kept as evidence: DNS wording wins over a generic timeout because "cannot
    resolve" is the more specific claim, and specificity is what makes the
    per-mode explanation below credible.
    """
    if not text:
        return None
    lowered = text.lower()
    lines = text.split("\n")
    for kind, needles in _NETWORK_PATTERNS:
        for needle in needles:
            if needle in lowered:
                return NetworkFailure(kind=kind, evidence=_evidence_line(lines, needle))
    return None


def _evidence_line(lines: Sequence[str], needle: str) -> str:
    """The line that matched, for the sentence that explains it.

    ``classify_network`` only calls this after the needle was found in the whole
    text, so an empty answer means the match straddled a newline — worth not
    crashing over, not worth inventing evidence for.
    """
    return next((line.strip()[:200] for line in lines if needle in line.lower()), "")


_KIND_PHRASE: Final[dict[NetworkKind, str]] = {
    "dns": "name resolution failed",
    "unreachable": "no route to the network",
    "host": "no route to the host",
    "connect_timeout": "the connection attempt timed out",
}


def network_note(mode: NetworkMode, failure: NetworkFailure) -> str:
    """The sentence that turns a confusing failure into a decision.

    Wording differs per network mode because the same stderr means three different
    things (§13-D8): under ``none`` it is the configuration working as designed,
    under ``internal`` it is a deliberate no-egress boundary, and under
    ``per_user_bridge`` it is a real fault worth investigating. Naming the config
    key and the reload signal is what keeps the model from trying to fix the network
    from inside a container that will never have one.
    """
    what = _KIND_PHRASE[failure.kind]
    evidence = f" The command reported: {failure.evidence}" if failure.evidence else ""
    if mode is NetworkMode.NONE:
        return (
            f"{what}: this sandbox runs with no network at all "
            "(`settings.sandbox.network_mode: none`, the default profile), so this "
            f"is expected behavior rather than a fault.{evidence} Nothing can be "
            "installed or fetched at runtime — the image prebakes the toolchain "
            "(docs/sandbox.md §2). Allowing egress is an operator change: edit "
            "`config/settings.yaml` and send SIGHUP to the service process "
            "(`kill -HUP <service pid>`); it cannot be done from inside a tool "
            "call."
        )
    if mode is NetworkMode.INTERNAL:
        return (
            f"{what}: this sandbox is on an internal-only network "
            "(`network_mode: internal`), so containers can reach each other but "
            f"nothing outside.{evidence} Widening it to `per_user_bridge` is an "
            "operator change to `config/settings.yaml` plus SIGHUP to the service."
        )
    return (
        f"{what}, and this sandbox is configured to allow egress "
        f"(`network_mode: per_user_bridge`), so the failure is real.{evidence} "
        "Check the address and port, then whether name resolution works (`getent "
        "hosts <name>`); a host firewall, an outbound proxy requirement, or the "
        "deployment's egress policy are the usual causes — none of them fixable "
        "from inside the container."
    )


#: Frames of a python traceback are the most expensive thing a failed network call
#: can leave in a transcript: every later turn re-sends them, and the only useful
#: part is the exception line at the end of each block.
_TRACEBACK_START: Final = "Traceback (most recent call last):"
_TRACEBACK_LINKS: Final = (
    "During handling of the above exception, another exception occurred:",
    "The above exception was the direct cause of the following exception:",
)


def fold_traceback(text: str) -> tuple[str, int]:
    """Replace each traceback block with its exception line; ``(text, frames)``.

    Every block, not just the last: python chains tracebacks (``urllib`` raising
    ``URLError`` from a ``gaierror`` is two blocks), and folding only the tail would
    leave the transcript holding the very frames this exists to remove — which is how
    this function failed its first docker run.

    Applied only when a network failure was recognized: a traceback from anything
    else is evidence the model may legitimately need, and quietly rewriting command
    output is a worse trade than one redundant frame dump. The fold announces itself,
    so a short answer is never mistaken for a short command.
    """
    if _TRACEBACK_START not in text:
        # Nothing to fold: return the caller's bytes untouched, trailing newline and
        # all — a "cleanup" that edits unrelated output is the thing to avoid.
        return text, 0
    lines = text.split("\n")
    out: list[str] = []
    frames = 0
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip().startswith(_TRACEBACK_START):
            out.append(line)
            index += 1
            continue
        index += 1
        closed = False
        while index < len(lines):
            candidate = lines[index]
            stripped = candidate.strip()
            if (
                not stripped
                or stripped.startswith(_TRACEBACK_START)
                or any(link in stripped for link in _TRACEBACK_LINKS)
            ):
                index += 1
                continue
            if candidate[:1].isspace():
                frames += 1
                index += 1
                continue
            # First unindented, non-separator line: the exception itself.
            out.append(f"…[traceback folded to its last line: {stripped}]")
            index += 1
            closed = True
            break
        if not closed:
            out.append("…[traceback folded]")
    return "\n".join(out).strip("\n"), frames


# ---------------------------------------------------------------------------
# bounding output
# ---------------------------------------------------------------------------


def bounded(
    text: str, *, max_lines: int | None = None, budget: int
) -> tuple[str, list[str]]:
    """Cut *text* to a line count and a byte budget, returning notes about it.

    Line-first, then bytes: a search result the model can page through is worth more
    than a byte-exact slice of one line, and the notes name the numbers so "there
    were more matches" is a fact rather than a suspicion.
    """
    notes: list[str] = []
    stripped = text.rstrip("\n")
    if not stripped:
        return "", notes
    lines = stripped.split("\n")
    if max_lines is not None and len(lines) > max_lines:
        notes.append(f"{len(lines) - max_lines} more lines not shown")
        lines = lines[:max_lines]
    body = "\n".join(lines)
    room = budget - NOTE_RESERVE_BYTES if budget > 4 * NOTE_RESERVE_BYTES else budget
    kept, omitted = truncate_text(body, max(0, room))
    if omitted:
        notes.append(f"{omitted:,} bytes of output omitted")
    return kept.rstrip("\n"), notes


def shell_exit_note(exit_code: int, timed_out: bool, timeout_s: float | None) -> str:
    """The exit-code sentence, with the two readings of 124 kept apart."""
    if timed_out:
        return (
            f"killed after {timeout_s:g}s by the sandbox timeout"
            if timeout_s
            else "killed by the sandbox timeout"
        )
    if exit_code == 0:
        return ""
    if exit_code > 128:
        return f"exit {exit_code} (killed by signal {exit_code - 128})"
    if exit_code == 127:
        return (
            "exit 127: command not found — the image prebakes bash, coreutils, git, "
            "rg, fd, find, jq and python3 (requests/httpx), and nothing can be "
            "installed at runtime; docs/sandbox.md §2 lists exactly what exists"
        )
    return f"exit {exit_code}"


def inner_timeout(limits_timeout_s: float, ceiling: float | None) -> float:
    """The container-side timeout for one call.

    Strictly inside the dispatcher's own budget (:data:`INNER_TIMEOUT_MARGIN_S`),
    because the container-side ``timeout(1)`` is what kills the process *group* —
    the outer cancellation only kills the docker client and would leak in-container
    work up to ``--pids-limit`` (docs/sandbox.md §5).
    """
    budget = limits_timeout_s
    if ceiling is not None:
        budget = min(budget, ceiling)
    inner = budget - INNER_TIMEOUT_MARGIN_S
    return max(MIN_INNER_TIMEOUT_S, inner)
