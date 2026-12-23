"""Turn the service's wire models into TypeScript (docs/plan.md T5.3, ADR-013).

ADR-013's premise is that the frontend must not hand-copy the API's shapes:
``Event`` and every request/response model already exist once, as pydantic classes
in ``service/app``, so the client's types are *generated* from them and committed.
``make gen-ts`` regenerates, ``make lint`` fails when the committed file no longer
matches, so "the TS says X and the server sends Y" becomes a build error instead of
a runtime surprise in a browser.

Pipeline, and why each seam is where it is::

    WIRE registry  ->  pydantic JSON Schema  ->  normalized schema docs  ->  node
    (explicit,        (the models' own          (this file: the only       (scripts/
     this file)        metadata)                 place making judgements)   codegen)

``scripts/codegen/compile.mjs`` is a thin wrapper over ``json-schema-to-typescript``
and makes no decisions; every judgement below lives in Python so it is reviewable
beside the models it reads and assertable from ``service/tests``.

Three normalizations are the substance of this file. Each is a claim about the wire,
which is why ``tests/unit/test_typescript_codegen.py`` checks all three against live
responses rather than trusting them:

1. **Response keys are always present.** A pydantic field with a default drops out of
   the schema's ``required`` list, which describes *input*. Output is the opposite:
   ``model_dump_json`` writes every field, so ``source_run_id`` arrives as ``null``
   rather than being absent — :class:`app.agent.events.Event`'s docstring makes that a
   stated property of the envelope, not an accident. Marking those keys optional would
   force every reducer to handle an ``undefined`` that never occurs. Request bodies
   keep their optionality; there, "the client may omit it" is the truth. ``Wire``
   carries the direction because nothing in a model's name says which side of the
   socket it belongs to.

2. **An object with a declared shape has no other keys.** Views are built
   field-by-field, so the emitted set is closed; without this,
   ``json-schema-to-typescript`` adds ``[k: string]: unknown`` to every interface,
   which defeats excess-property checking on the request side and lets a reducer
   invent fields on the response side. Free-form ``dict[str, Any]`` members carry no
   ``properties`` and stay ``Record<string, unknown>``.

3. **Docstrings stay in Python.** ``description`` would otherwise be copied into the TS
   as JSDoc — hundreds of lines of internal narrative (``§`` references, milestone
   tags, ``:attr:`` roles) in a client-facing file, and worse, *rewording a comment*
   would then show up as wire drift. Keeping the drift signal about shape is what
   makes people read the diff when it fires.

**The generator never invents shape the producer does not have.** ``Event.payload`` and
``ApiError.details`` are untyped ``dict[str, Any]`` in Python, so they are
``Record<string, unknown>`` in TypeScript; the milestone that types the producer (T6.8
for tool payloads, M8 for HITL) extends this registry and the client type follows.
Same reasoning keeps ``RunView.status`` an inline literal union rather than a
fabricated ``RunStatus`` enum the server does not declare.

The entry point is the Makefile: ``make gen-ts`` writes, ``make gen-ts`` +
``git diff --exit-code`` is §11's check, and ``make lint`` runs ``--check``, which
compares without mutating the working tree.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
CODEGEN_DIR = SCRIPTS_DIR / "codegen"
NODE_DRIVER = CODEGEN_DIR / "compile.mjs"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
import _ops

_ops.bootstrap()

from app.agent.events import (
    Event,
    InterruptRaisedPayload,
    InterruptResolvedPayload,
    MessageSteeredPayload,
    SubagentFinishedPayload,
    SubagentStartedPayload,
    ToolArgsDeltaPayload,
    ToolCallOutcomePayload,
    ToolCallStartedPayload,
)
from app.api import (
    attachments,
    auth,
    capabilities,
    interrupts,
    messages,
    runs,
    threads,
    workspaces,
)
from app.core.errors import VALIDATION_FAILED_CODE, AppError
from app.hitl.interrupts import Interrupt
from app.hitl.prompts import (
    PermissionAnswer,
    PermissionPrompt,
    PlanAnswer,
    PlanPrompt,
    QuestionAnswer,
    QuestionPrompt,
)

#: §11's landing place for generated client types. Committed on purpose: the
#: frontend must build without running codegen, and a reviewer must see a wire change
#: as a diff of this file.
OUTPUT_PATH = REPO_ROOT / "web" / "src" / "types" / "generated" / "api.ts"

#: Filename of the node driver's input, also what ``--schema-out`` leaves behind for
#: the tests to assert on (they need no Node to check the schema's honesty).
INPUT_NAME = "inputs.json"

Direction = Literal["request", "response"]


class CodegenError(RuntimeError):
    """A generation failure with an operator-readable reason (exit code 1)."""


@dataclass(frozen=True)
class Wire:
    """One pydantic model on the wire, with the side of the socket it belongs to."""

    model: type[Any]
    direction: Direction


@dataclass(frozen=True)
class Root:
    """A named, self-contained schema document ready for the node driver."""

    name: str
    schema: dict[str, Any]


#: Every type the browser may depend on. Explicit rather than discovered from
#: FastAPI's OpenAPI output for two reasons: that machinery names request bodies
#: after the function (``Body_create_thread_threads_post``), a worse TS name than the
#: class already has; and a written-out list is what the completeness guard in
#: ``tests/unit/test_typescript_codegen.py`` diffs against the real routers, so
#: "someone added an endpoint and no type" fails a test instead of leaving the
#: frontend to hand-write the shape.
WIRE: tuple[Wire, ...] = (
    # The event envelope: §7's SSE `data:` and `GET /runs/{id}/events` share it.
    Wire(Event, "response"),
    # Tool-call payloads (T6.8). `Event.payload` itself stays
    # `Record<string, unknown>` — one envelope carries twenty-odd event types, and a
    # discriminated union of all of them is a bigger change than this milestone. What
    # these three give the client is the *shape* the loop actually emits, so the
    # reducer narrows against a generated type instead of inventing keys: the
    # producer and the client type are now one definition. Later payloads join here as
    # their producers get typed (T8.2 may add the permission pair beside the
    # interrupt pair, which landed with T8.1 below).
    Wire(ToolCallStartedPayload, "response"),
    Wire(ToolArgsDeltaPayload, "response"),
    Wire(ToolCallOutcomePayload, "response"),
    # Interrupt payloads (T8.1). The pair the approval dialog keys on: raised
    # carries the render-ready prompt, resolved one ``status`` for all three
    # endings (the frozen vocabulary has no expired/cancelled event).
    Wire(InterruptRaisedPayload, "response"),
    Wire(InterruptResolvedPayload, "response"),
    # The steering frame (T8.6): `message.steered` says these rows are in the model's next
    # request. Registered because the panel marks a queued note as read from it, and a
    # renamed field must be a codegen diff rather than a chip that never updates.
    Wire(MessageSteeredPayload, "response"),
    # The delegation pair (T10.3): the boundary frames a parent authors about a child run.
    # Registered for the same reason as the interrupt pair — a reducer that hangs a subagent's
    # frames under a `task` card needs the id they join on from the producer, not from a
    # hand-written guess — and because `run_id` here is the value every child frame carries in
    # its `source_run_id`, which makes the two models one contract that only codegen can keep
    # in step.
    Wire(SubagentStartedPayload, "response"),
    Wire(SubagentFinishedPayload, "response"),
    # The interrupt row as a contract object, and the permission kind's two shapes
    # (T8.2). ``Interrupt`` is what ``GET /interrupts`` pages with and what a resolve
    # answers with — the dialog must be able to attribute an answer, not just render the
    # question. ``PermissionPrompt``/``PermissionAnswer`` are registered here as well as
    # nested inside the row, because the prompt also travels on the SSE frame's open
    # ``payload`` dict: a reducer that narrows it has to get the shape from the producer,
    # and §13-D6's rule ("no configuration identity in a prompt") is only checkable in
    # the client once the client has the field names.
    Wire(Interrupt, "response"),
    Wire(PermissionPrompt, "response"),
    Wire(PermissionAnswer, "response"),
    # The question kind (T8.3), registered for the same two reasons as the permission pair:
    # its prompt rides an SSE frame's open ``payload`` dict, and its answer is the body of
    # a resolve request — so a dialog that renders four questions and posts four answers
    # gets both shapes from their producers. The nested ``QuestionItem``/``QuestionOption``
    # and ``QuestionAnswerItem`` come along with them (the driver inlines nested models),
    # which is what lets T8.5 render the card without inventing a key.
    Wire(QuestionPrompt, "response"),
    Wire(QuestionAnswer, "request"),
    # The plan kind (T8.4), registered for the same two reasons. ``PlanPrompt`` carries the
    # mode offer set the card renders — so a dialog knows which buttons are legal without
    # guessing — and ``PlanAnswer`` is the resolve body: one decision plus a mode chosen from
    # that set, and nothing else (a client may not name a mode it was never offered).
    Wire(PlanPrompt, "response"),
    Wire(PlanAnswer, "request"),
    # Threads.
    Wire(threads.ThreadView, "response"),
    Wire(threads.ActiveRunView, "response"),
    Wire(threads.ThreadDetail, "response"),
    Wire(threads.ThreadListResponse, "response"),
    Wire(threads.CreateThreadBody, "request"),
    # Messages.
    Wire(messages.MessagePartView, "response"),
    Wire(messages.MessageView, "response"),
    Wire(messages.MessagePage, "response"),
    # T14.5: `attachments` is a live field — the reference item shape belongs
    # to the client contract from now on (extra=forbid, one string key).
    Wire(messages.AttachmentRef, "request"),
    Wire(messages.PostMessageBody, "request"),
    Wire(messages.RunAccepted, "response"),
    # §7's steering pair (T8.6). The body deliberately has no `attachments` and no `run_id`,
    # and the answer carries `run_status` — so the client type is where "you cannot name the
    # run you are steering, and the server tells you what it is waiting on" is recorded.
    Wire(messages.SteerBody, "request"),
    Wire(messages.SteerAccepted, "response"),
    # Attachments (T14.3): the staged-upload view. The POST body is multipart
    # (not a generated type); this is the response the composer keeps and the
    # message body later references by `attachment_id`.
    Wire(attachments.AttachmentView, "response"),
    # Workspace browse (M17/T17.3): the status view the page header renders.
    # The raw-bytes route has no response model on purpose (streams a file),
    # and the later shapes (file page / preview / reset view) join this block
    # as their endpoints land.
    Wire(workspaces.WorkspaceStateView, "response"),
    Wire(workspaces.WorkspaceFileEntry, "response"),
    Wire(workspaces.WorkspaceFilePage, "response"),
    Wire(workspaces.WorkspacePreview, "response"),
    Wire(workspaces.WorkspaceResetView, "response"),
    # Interrupts (T8.2): the badge page and the resolve pair.
    Wire(interrupts.InterruptPage, "response"),
    Wire(interrupts.ResolveBody, "request"),
    Wire(interrupts.ResolveResponse, "response"),
    # Runs.
    Wire(runs.TokenTotals, "response"),
    Wire(runs.RunView, "response"),
    Wire(runs.RunEventsPage, "response"),
    Wire(runs.CancelRunResponse, "response"),
    # Capabilities and MCP status.
    Wire(capabilities.CapabilityTool, "response"),
    Wire(capabilities.CapabilitySkill, "response"),
    Wire(capabilities.CapabilityAgent, "response"),
    Wire(capabilities.CapabilitiesResponse, "response"),
    Wire(capabilities.MCPServerStatus, "response"),
    # Auth.
    Wire(auth.RegisterBody, "request"),
    Wire(auth.LoginBody, "request"),
    Wire(auth.PasswordChangeBody, "request"),
    Wire(auth.AuthUser, "response"),
    Wire(auth.RegisterResponse, "response"),
    Wire(auth.LoginResponse, "response"),
    Wire(auth.MeResponse, "response"),
    Wire(auth.LogoutResponse, "response"),
    Wire(auth.PasswordChangeResponse, "response"),
)


# --- the error envelope -----------------------------------------------------------

# The error body comes from `app.core.errors._envelope`, not from a pydantic model,
# so its schema is written here. That is a real coupling, and it is tested rather
# than assumed: `tests/unit/test_typescript_codegen.py` posts failures through every
# handler and validates the bodies against exactly this document. `details` stays
# free-form because each error class chooses its own keys, and `request_id` is
# nullable because the same envelope is produced off the HTTP path, where there is no
# ambient request id.

_ERROR_DETAILS: dict[str, Any] = {"type": "object", "additionalProperties": True}


def error_codes() -> list[str]:
    """The published ``error.code`` values: every ``AppError`` subclass's code, the
    base class's own (which the 500 handler uses) and the code the validation handler
    synthesizes without a class. ``AppError.__init_subclass__`` forces a subclass to
    declare ``code``, so adding an error class extends this list on its own."""
    codes: set[str] = {AppError.code, VALIDATION_FAILED_CODE}
    stack: list[type[Any]] = [AppError]
    while stack:
        cls = stack.pop()
        codes.add(cls.code)
        stack.extend(cls.__subclasses__())
    return sorted(codes)


def error_roots() -> tuple[Root, ...]:
    """``ApiError`` and the ``{"error": …}`` wrapper, as schema documents."""
    defs = {
        "ApiErrorCode": {"type": "string", "enum": error_codes()},
        "ApiError": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "code": {"$ref": "#/$defs/ApiErrorCode"},
                "message": {"type": "string"},
                "request_id": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                "details": _ERROR_DETAILS,
            },
            "required": ["code", "message", "request_id"],
        },
    }
    return (
        Root("ApiError", {"$defs": defs, "$ref": "#/$defs/ApiError"}),
        Root(
            "ApiErrorEnvelope",
            {
                "$defs": defs,
                "type": "object",
                "additionalProperties": False,
                "properties": {"error": {"$ref": "#/$defs/ApiError"}},
                "required": ["error"],
            },
        ),
    )


# --- normalization ----------------------------------------------------------------

#: JSON Schema *annotation* keys, dropped (see note 3 in the module docstring). The
#: recursion strips them inside schema nodes only, never at a ``properties`` mapping,
#: which is why a model field actually called ``title`` survives.
_DROP_KEYS = frozenset({"title", "description", "examples", "deprecated"})

#: Keywords whose value is itself a schema.
_SINGLE_SCHEMA_KEYS = frozenset(
    {"items", "not", "contains", "propertyNames", "if", "then", "else"}
)
#: Keywords whose value is a list of schemas.
_SCHEMA_LIST_KEYS = frozenset({"anyOf", "allOf", "oneOf", "prefixItems"})
#: Keywords whose value is a *name -> schema* mapping.
_SCHEMA_MAP_KEYS = frozenset(
    {"properties", "patternProperties", "$defs", "definitions"}
)


def _normalize(node: Any, *, complete_keys: bool, closed: bool) -> Any:
    """Rewrite one schema node for client consumption.

    Anything not dispatched here is a *value* (``enum`` members, ``const``,
    ``default``, scalars like ``type``/``format``/``minimum``) and is copied verbatim:
    an enum member named ``"description"``, or a default holding ``{"title": …}``,
    must not be edited by a metadata-stripping pass.
    """
    if not isinstance(node, dict):
        return node

    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _DROP_KEYS:
            continue
        if key in _SINGLE_SCHEMA_KEYS:
            out[key] = _normalize(value, complete_keys=complete_keys, closed=closed)
        elif key in _SCHEMA_LIST_KEYS:
            out[key] = [
                _normalize(item, complete_keys=complete_keys, closed=closed)
                for item in value
            ]
        elif key in _SCHEMA_MAP_KEYS:
            out[key] = {
                name: _normalize(sub, complete_keys=complete_keys, closed=closed)
                for name, sub in value.items()
            }
        elif key == "additionalProperties" and isinstance(value, dict):
            out[key] = _normalize(value, complete_keys=complete_keys, closed=closed)
        else:
            out[key] = value

    if "properties" in out:
        if closed:
            out["additionalProperties"] = False
        if complete_keys:
            # Note 1 in the module docstring: every declared key is on the wire.
            out["required"] = sorted(
                set(out.get("required", ())) | set(out["properties"])
            )
    return out


def model_root(wire: Wire) -> Root:
    model = wire.model
    # ``extra="allow"`` is the one case where claiming a closed key set would lie.
    # Every view in the service is closed, and the guard tests prove it by validating
    # real responses — which would carry keys the interface forbids.
    allow_extras = model.model_config.get("extra") == "allow"
    return Root(
        model.__name__,
        _normalize(
            model.model_json_schema(),
            complete_keys=wire.direction == "response",
            closed=not allow_extras,
        ),
    )


def build_roots() -> list[Root]:
    """Every generated type, deduplicated by name and sorted for a stable diff."""
    roots: dict[str, dict[str, Any]] = {}
    for wire in WIRE:
        root = model_root(wire)
        _merge(roots, root)
    for root in error_roots():
        _merge(roots, root)
    return [Root(name, roots[name]) for name in sorted(roots)]


def _merge(roots: dict[str, dict[str, Any]], root: Root) -> None:
    previous = roots.get(root.name)
    if previous is not None and previous != root.schema:
        raise CodegenError(
            f"two wire models claim the TS name {root.name!r} with different shapes; "
            "rename one, or the client cannot tell them apart"
        )
    roots[root.name] = root.schema


# --- emitting ---------------------------------------------------------------------

_HEADER = """// GENERATED FILE — DO NOT EDIT.
// Produced by scripts/gen_typescript.py from the service's pydantic wire models
// (docs/plan.md T5.3, ADR-013). Change the Python models, then run `make gen-ts`
// and commit the result; `make lint` fails if this file no longer matches.
//
// Reading the shapes:
//   * field names are snake_case, exactly as the API sends and accepts them;
//   * every key of a response type is present (a nullable value is `T | null`,
//     never an absent key), so a reducer needs no `undefined` handling;
//   * a request body keeps `?` on fields the server defaults;
//   * `Record<string, unknown>` members (`Event.payload`, `ApiError.details`) are
//     untyped at the producer today — narrow them with a type guard in web/lib,
//     and when the producer gains a model the type here gains it too;
//   * `ApiErrorEnvelope` is the body of every *handled* failure. A 404/405 raised by
//     routing itself (unknown path or method) is Starlette's `{"detail": ...}`.
"""

_DECL_RE = re.compile(r"^export\s+(?:default\s+)?(?:interface|type|const|enum)\s+(\w+)")


def _declarations(ts: str, *, from_root: str) -> list[tuple[str, str]]:
    """Split compiled output into top-level declarations.

    Column-0 ``export`` is the only thing ``json-schema-to-typescript`` emits at the
    top level; anything else (an ``import``, a stray comment) means the tool changed
    its output shape, so the build fails rather than silently dropping types.
    """
    out: list[tuple[str, str]] = []
    for chunk in re.split(r"(?m)^(?=export )", ts.strip()):
        chunk = chunk.strip()
        if not chunk:
            continue
        match = _DECL_RE.match(chunk)
        if match is None:
            raise CodegenError(
                f"unexpected TypeScript from {from_root}: {chunk[:60]!r} is not an "
                "exported declaration"
            )
        out.append((match.group(1), chunk))
    return out


def _node(*args: str) -> str:
    """Run the node driver, raising :class:`CodegenError` with its stderr on failure."""
    if not (CODEGEN_DIR / "node_modules").is_dir():
        raise CodegenError(
            "TypeScript toolchain is not installed. Run: npm ci --prefix scripts/codegen"
        )
    proc = subprocess.run(
        ["node", str(NODE_DRIVER), *args],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(REPO_ROOT),
    )
    if proc.returncode != 0:
        raise CodegenError(f"node codegen driver failed:\n{proc.stderr.strip()}")
    return proc.stdout


def compile_roots(roots: list[Root]) -> tuple[str, str]:
    """Compile schema documents; returns ``(tool version, sorted declarations)``."""
    payload = {"roots": [{"name": root.name, "schema": root.schema} for root in roots]}
    with tempfile.TemporaryDirectory(prefix="vanilla-codegen-") as tmp:
        path = Path(tmp) / INPUT_NAME
        path.write_text(json.dumps(payload), encoding="utf-8")
        report = json.loads(_node("compile", str(path)))

    seen: dict[str, str] = {}
    for block in report["blocks"]:
        for name, text in _declarations(block["ts"], from_root=block["name"]):
            previous = seen.get(name)
            if previous is not None and previous != text:
                raise CodegenError(
                    f"type {name!r} was emitted twice with different bodies (while "
                    f"compiling {block['name']}):\n--- first ---\n{previous}\n"
                    f"--- second ---\n{text}"
                )
            seen[name] = text
    if not seen:
        raise CodegenError("codegen produced no declarations")
    return str(report["toolVersion"]), "\n\n".join(seen[n] for n in sorted(seen)) + "\n"


def _prettify(text: str) -> str:
    """Format the composed file at prettier's defaults (see the driver's header)."""
    with tempfile.TemporaryDirectory(prefix="vanilla-codegen-") as tmp:
        path = Path(tmp) / OUTPUT_PATH.name
        path.write_text(text, encoding="utf-8")
        return _node("format", str(path))


def render() -> str:
    version, body = compile_roots(build_roots())
    return _prettify(f"{_HEADER}\n// json-schema-to-typescript {version}\n\n{body}")


# --- entry point ------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate web/src/types/generated/api.ts from the wire models.",
    )
    parser.add_argument(
        "--schema-out",
        type=Path,
        metavar="DIR",
        help=f"write only the normalized schema inputs (DIR/{INPUT_NAME}) and exit; "
        "needs no Node, which is what the guard tests read",
    )
    parser.add_argument(
        "--out",
        type=Path,
        metavar="DIR",
        help=f"write DIR/{OUTPUT_PATH.name} instead of "
        f"{OUTPUT_PATH.relative_to(REPO_ROOT)}",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="do not write; exit 1 if the committed file differs (this is `make lint`)",
    )
    args = parser.parse_args(argv)

    if args.schema_out is not None:
        if args.check or args.out is not None:
            parser.error("--schema-out cannot be combined with --check or --out")
        args.schema_out.mkdir(parents=True, exist_ok=True)
        payload = {"roots": _input_docs(build_roots())}
        (args.schema_out / INPUT_NAME).write_text(
            json.dumps(payload, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(
            f"gen-ts: wrote {args.schema_out / INPUT_NAME} ({len(payload['roots'])} roots)"
        )
        return 0

    generated = render()
    target = OUTPUT_PATH if args.out is None else args.out / OUTPUT_PATH.name

    if args.check:
        if not target.is_file():
            print(f"gen-ts --check: {target} does not exist", file=sys.stderr)
            return 1
        current = target.read_text(encoding="utf-8")
        if current == generated:
            print(f"gen-ts: no drift ({len(generated.splitlines())} lines)")
            return 0
        rel = target.relative_to(REPO_ROOT)
        sys.stderr.write(
            f"gen-ts --check: {rel} is stale\n"
            + "".join(
                difflib.unified_diff(
                    current.splitlines(keepends=True),
                    generated.splitlines(keepends=True),
                    fromfile=f"a/{rel}",
                    tofile=f"b/{rel}",
                )
            )
            + f"\nFix: make gen-ts && git add {rel}\n"
        )
        return 1

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(generated, encoding="utf-8")
    print(f"gen-ts: wrote {target.relative_to(REPO_ROOT)}")
    return 0


def _input_docs(roots: list[Root]) -> list[dict[str, Any]]:
    return [{"name": root.name, "schema": root.schema} for root in roots]


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except CodegenError as exc:
        print(f"gen-ts: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
