"""Guards for the TypeScript codegen (docs/plan.md T5.3, ADR-013).

``make lint`` already answers "does ``web/src/types/generated/api.ts`` still match the
models?" — but only on a machine that has run ``npm ci --prefix scripts/codegen``, and
only about *text*. The questions that actually decide whether the frontend can trust
the file are about the schema behind it, and they need no Node, so they live here:

* **Is anything missing?** A wire model nobody registered would simply not exist in the
  client, and the drift gate would pass — nothing changed in the file. Two checks close
  that: every ``BaseModel`` in ``app/api`` must be registered, and every
  ``response_model`` the real routers declare must be registered.
* **Is anything invented?** The normalizations in :mod:`scripts.gen_typescript` promote
  response keys to required and close object shapes. Both are claims about bytes on the
  wire, so real responses from the booted app are validated against the emitted schemas
  — a claim that is merely *plausible* is a failure here.
* **Is the stripping too eager?** ``title`` and ``description`` are JSON Schema
  annotations *and* real field names (``CreateThreadBody.title``,
  ``CapabilityTool.description``). The recursion must know which level it is on.

No test in this file runs Node: ``--schema-out`` is the generator's node-free half, and
the committed ``api.ts`` is read as text. Whether the TS *matches* the schema is the
drift gate's job; whether the schema tells the truth is this file's.
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import typing
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from fastapi import FastAPI
from http_app import API, PW, Session, envelope, new_thread, parse_frames, wait_status
from pydantic import BaseModel

from app.agent.events import EventType
from app.api import auth, capabilities, interrupts, messages, runs, threads

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "gen_typescript.py"
GENERATED = REPO_ROOT / "web" / "src" / "types" / "generated" / "api.ts"

#: The modules whose public ``BaseModel`` subclasses are wire contract.
API_MODULES = (auth, capabilities, interrupts, messages, runs, threads)


@pytest.fixture(scope="module")
def gen() -> Any:
    """The generator module itself (``scripts/`` is not an importable package).

    Registered in :data:`sys.modules` before execution because the module declares
    ``@dataclass`` types with ``from __future__ import annotations``: ``dataclasses``
    resolves an annotation's module through ``sys.modules`` and raises ``AttributeError``
    on ``None`` if the module being defined is not in there yet.
    """
    spec = importlib.util.spec_from_file_location("gen_typescript", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["gen_typescript"] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        del sys.modules["gen_typescript"]


@pytest.fixture(scope="module")
def inputs(gen: Any, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """``{type name: normalized schema document}``, via the node-free CLI half."""
    out = tmp_path_factory.mktemp("codegen")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--schema-out", str(out)],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(REPO_ROOT / "service"),
    )
    assert proc.returncode == 0, proc.stderr
    doc = json.loads((out / gen.INPUT_NAME).read_text(encoding="utf-8"))
    return {root["name"]: root["schema"] for root in doc["roots"]}


@pytest.fixture(scope="module")
def generated_ts() -> str:
    return GENERATED.read_text(encoding="utf-8")


def _validate(instance: Any, schema: Any, *, label: str) -> None:
    try:
        jsonschema.validate(instance, schema)
    except jsonschema.ValidationError as exc:  # pragma: no cover - failure path
        pytest.fail(
            f"{label} does not match the generated schema: {exc.message} "
            f"at {list(exc.absolute_path)}\ninstance: {json.dumps(instance)[:400]}"
        )


# --- is anything missing? ---------------------------------------------------------


def test_every_api_model_is_registered(gen: Any) -> None:
    """A view class added to ``app/api`` without a registry entry is invisible here.

    Definition-site only (``__module__``), so imported helpers and base classes do not
    have to be registered twice.
    """
    registered = {wire.model.__name__ for wire in gen.WIRE}
    defined = {
        cls.__name__
        for module in API_MODULES
        for cls in vars(module).values()
        if isinstance(cls, type)
        and issubclass(cls, BaseModel)
        and cls.__module__ == module.__name__
    }
    missing = defined - registered
    assert not missing, (
        f"{sorted(missing)} are wire models but not in gen_typescript.WIRE — "
        "the client would be missing them and `make gen-ts` would show no drift"
    )


#: §7's one liveness route answers a bare ``{"status": "ok"}`` and is not a contract the
#: frontend imports, so it is the only response the client does not get a type for. A
#: new entry here means "this endpoint's shape is hand-written in ``web/``" — the thing
#: ADR-013 exists to prevent, so it should be a decision, not a default.
MODELLESS_ROUTES = frozenset({"/healthz"})


async def test_every_route_response_model_is_registered(
    booted: tuple[FastAPI, Any], gen: Any
) -> None:
    """Catches a route answering with a model from somewhere else (an ``app.db`` row
    type, say) — which would publish a shape the client never learned about — and one
    answering with an ad-hoc type, which is the same hole wearing a different hat."""
    registered = {wire.model.__name__ for wire in gen.WIRE}
    offenders: list[str] = []
    for route in booted[0].routes:
        model = getattr(route, "response_model", None)
        if model is None:
            continue
        path = getattr(route, "path", "?")
        classes = _model_classes(model)
        if not classes:
            if path not in MODELLESS_ROUTES:
                offenders.append(f"{path} -> {model!r} has no pydantic model")
            continue
        offenders += [
            f"{path} -> {cls.__name__}"
            for cls in classes
            if cls.__name__ not in registered
        ]
    assert not offenders, f"unregistered response models: {offenders}"
    assert MODELLESS_ROUTES <= {
        getattr(route, "path", "") for route in booted[0].routes
    }, "the exemption list names a route that no longer exists — delete it here"


def _model_classes(annotation: Any) -> list[type[BaseModel]]:
    """Unwrap ``ThreadView`` / ``list[MCPServerStatus]`` to the model classes."""
    if isinstance(annotation, type):
        return [annotation] if issubclass(annotation, BaseModel) else []
    out: list[type[BaseModel]] = []
    for arg in typing.get_args(annotation):
        out.extend(_model_classes(arg))
    return out


def test_committed_file_declares_every_generated_type(
    inputs: dict[str, Any], generated_ts: str
) -> None:
    """The file a browser imports must hold one declaration per emitted type — the
    hand-deleted-type case the textual drift gate would also catch, caught here too
    because this file runs on machines that never installed the Node toolchain."""
    for name in inputs:
        assert re.search(
            rf"^export (?:interface|type) {name}\b", generated_ts, re.MULTILINE
        ), (
            f"{name} is generated but absent from {GENERATED.name} — was the "
            "committed file edited by hand?"
        )


# --- is the stripping position-aware? --------------------------------------------


def test_model_fields_all_reach_the_schema(gen: Any, inputs: dict[str, Any]) -> None:
    """Every declared field must survive normalization, under its own name.

    ``title`` is both a JSON Schema annotation and a real column of ``threads``, so a
    stripper that descends into a ``properties`` mapping would delete the field and the
    client would silently lose the ability to name a thread.
    """
    for wire in gen.WIRE:
        name = wire.model.__name__
        schema = inputs[name]
        doc = schema.get("$defs", {}).get(name, schema)
        assert set(wire.model.model_fields) == set(doc["properties"]), (
            f"{name}: the generated shape no longer has the model's fields"
        )


#: What a surviving JSDoc block may say: the constraint tags
#: ``json-schema-to-typescript`` renders from ``minItems``/``maxItems``/``minLength``/
#: ``maxLength``/``minimum``/``maximum``. Nothing else, because the generator drops
#: ``description`` before handing a schema to the driver (``gen_typescript._DROP_KEYS``).
_JSDOC_CONSTRAINT_TAGS = frozenset(
    {
        "@minItems",
        "@maxItems",
        "@minLength",
        "@maxLength",
        "@minimum",
        "@maximum",
    }
)


def test_no_docstrings_leak_into_the_client(generated_ts: str) -> None:
    """Note 3 of the generator: ``description`` stays in Python.

    ``§`` appears in the models' docstrings but nowhere in a legitimate shape, so that
    assertion is the one about narrative. ``/**`` is subtler than the original blanket
    "none of these" — ``json-schema-to-typescript`` renders a *description* that way, but so
    does a bare constraint: T8.3's question models are the first wire shapes to carry
    ``minItems``/``maxItems``, and what they produce is the tuple union plus a tag saying so
    ("a card renders one to four questions"), which is exactly what a client should know.
    So the check is now the one the guard always meant: a JSDoc block may carry constraint
    tags and nothing else. Prose — ours or anyone's — still fails here.
    """
    assert "§" not in generated_ts
    for block in re.findall(r"/\*\*(.*?)\*/", generated_ts, flags=re.DOTALL):
        for line in block.splitlines():
            stripped = line.strip().removeprefix("*").strip()
            if not stripped:
                continue
            tag, _, value = stripped.partition(" ")
            assert tag in _JSDOC_CONSTRAINT_TAGS, (
                f"prose reached the client's types: {stripped!r}"
            )
            assert value.strip().replace(".", "", 1).isdigit(), (
                f"a constraint tag with no number reached the client: {stripped!r}"
            )


# --- are the normalization claims true? ------------------------------------------


def test_response_types_are_closed_and_complete(
    inputs: dict[str, Any], gen: Any
) -> None:
    """Notes 1 and 2, checked against every node the generator claims is a model."""
    responses = {w.model.__name__ for w in gen.WIRE if w.direction == "response"}
    checked = 0
    for name in responses:
        for node in _object_nodes(inputs[name]):
            if node.get("additionalProperties") is True:
                continue  # a free-form dict[str, Any] member, not a model
            assert node.get("additionalProperties") is False, f"{name}: open object"
            assert set(node["properties"]) <= set(node.get("required", [])), (
                f"{name}: a key the server always sends is optional in the client"
            )
            checked += 1
    assert checked > 20


def test_request_types_keep_defaults_optional(inputs: dict[str, Any], gen: Any) -> None:
    """The other side of the socket: "the server will fill this in" belongs to a
    request body, where omitting the key is legal and meaningful."""
    for wire in gen.WIRE:
        if wire.direction != "request":
            continue
        name = wire.model.__name__
        doc = inputs[name]
        expected = {
            f for f, field in wire.model.model_fields.items() if field.is_required()
        }
        assert set(doc.get("required", [])) == expected, (
            f"{name}: request optionality drift"
        )


def _object_nodes(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Every schema node in a document that declares ``properties`` (root + ``$defs``)."""
    nodes = [doc] if "properties" in doc else []
    for definition in doc.get("$defs", {}).values():
        if "properties" in definition:
            nodes.append(definition)
    return nodes


# --- the event vocabulary --------------------------------------------------------


def test_event_type_union_is_the_published_vocabulary(inputs: dict[str, Any]) -> None:
    """§4 publishes the event values, and the client union is what T5.4's reducer
    matches on; ``StrEnum``'s bare-member mistake (an empty union) dies here.

    The count is the vocabulary's own guard: adding a member has to be a *deliberate*
    edit here too (T8.6 added ``message.steered``, which is 27 — the first extension since
    T4.4 froze the list, and the guard's own comment says a new value must arrive with its
    reducer case and its docs line, both of which exist)."""
    enum_schema = inputs["Event"]["$defs"]["EventType"]
    assert enum_schema["enum"] == [item.value for item in EventType]
    assert len(enum_schema["enum"]) == 27
    # Named, not inlined per use: one type, so a reducer can annotate with it.
    assert inputs["Event"]["properties"]["type"] == {"$ref": "#/$defs/EventType"}


async def test_sse_frames_validate_against_the_event_schema(
    user: Session, inputs: dict[str, Any]
) -> None:
    """The frame body is ``Event.model_dump_json()``, so the emitted envelope keys are a
    claim about that serializer (T5.1) — including the nullable ``source_run_id`` that a
    client must not have to treat as absent."""
    thread_id = await new_thread(user)
    posted = await user.post(
        f"/threads/{thread_id}/messages",
        json={"content": "hello", "client_msg_id": "codegen-1"},
    )
    assert posted.status_code == 202, posted.text
    run_id = posted.json()["run_id"]
    await wait_status(user, run_id, "completed")
    async with user.stream(f"/threads/{thread_id}/stream", run_id=run_id) as response:
        raw = (await response.aread()).decode("utf-8")

    data = [json.loads(frame["data"]) for frame in parse_frames(raw) if "data" in frame]
    assert data, "no event frames came back"
    for item in data:
        _validate(item, inputs["Event"], label=f"event {item.get('type')}")


# --- the error envelope ----------------------------------------------------------


def test_error_code_union_is_every_published_code(
    gen: Any, inputs: dict[str, Any], generated_ts: str
) -> None:
    codes = gen.error_codes()
    assert inputs["ApiError"]["$defs"]["ApiErrorCode"]["enum"] == codes
    union = re.search(r"export type ApiErrorCode =([^;]+);", generated_ts, re.MULTILINE)
    assert union, "ApiErrorCode is missing from the committed file"
    emitted = re.findall(r'"([^"]+)"', union.group(1))
    assert emitted == codes, (
        "the committed union no longer matches AppError's subclasses"
    )


async def test_error_bodies_validate_against_the_envelope(
    user: Session, anonymous: Any, inputs: dict[str, Any]
) -> None:
    """``_envelope`` is hand-built Python, not a pydantic model, so its schema is the
    one place this generator writes shape by hand — which is exactly why it is checked
    against bodies that came out of the real handlers.

    Also the §8.6 check in its executable form: nothing but ``code``/``message``/
    ``request_id``/``details`` may ride an error body.
    """
    unauthenticated = await anonymous.get(f"{API}/threads")
    missing_thread = await user.get("/threads/does-not-exist")
    bad_type = await user.post("/threads", json={"temperature": "hot"})
    bad_model = await user.post("/threads", json={"model": "not-in-the-snapshot"})
    no_csrf = await user.post("/threads", json={}, csrf=False)
    # T14.5: an attachment ref with the wrong key (`name` instead of the
    # single `attachment_id`) is now a schema-time rejection — AttachmentRef
    # is extra="forbid" — so it rides validation_failed like any bad body. The
    # old free-form `dict` (which 422'd as unsupported_field until M6) is gone.
    attachments = await user.post(
        f"/threads/{await new_thread(user)}/messages",
        json={"content": "hi", "attachments": [{"name": "a.txt"}]},
    )

    bodies = {
        "401 unauthenticated": unauthenticated,
        "404 not found": missing_thread,
        "422 validation_failed": bad_type,
        "400 invalid_request": bad_model,
        "403 permission_denied": no_csrf,
        "422 attachment shape": attachments,
    }
    for label, response in bodies.items():
        _validate(response.json(), inputs["ApiErrorEnvelope"], label=label)
        code = envelope(response)["code"]
        assert code in inputs["ApiError"]["$defs"]["ApiErrorCode"]["enum"], label


# --- happy-path payloads ---------------------------------------------------------


async def test_read_responses_validate_against_the_generated_types(
    user: Session, inputs: dict[str, Any]
) -> None:
    """One pass over every response family the client is allowed to depend on, checked
    structurally rather than field-by-field (the route tests do that): this is the test
    that fails if a normalization claim stops being true."""
    created = await user.post("/threads", json={"title": "codegen thread"})
    assert created.status_code == 201, created.text
    _validate(created.json(), inputs["ThreadView"], label="POST /threads")

    thread_id = created.json()["id"]
    detail = await user.get(f"/threads/{thread_id}")
    _validate(detail.json(), inputs["ThreadDetail"], label="GET /threads/{id}")
    assert detail.json()["active_run"] is None, "a closed key must still be present"

    listing = await user.get("/threads", limit=5)
    _validate(listing.json(), inputs["ThreadListResponse"], label="GET /threads")

    posted = await user.post(
        f"/threads/{thread_id}/messages",
        json={"content": "count to three", "client_msg_id": "codegen-2"},
    )
    assert posted.status_code == 202, posted.text
    _validate(posted.json(), inputs["RunAccepted"], label="POST /messages")
    run_id = posted.json()["run_id"]
    await wait_status(user, run_id, "completed")

    run = await user.get(f"/runs/{run_id}")
    _validate(run.json(), inputs["RunView"], label="GET /runs/{id}")

    events = await user.get(f"/runs/{run_id}/events", limit=10, include_internal="true")
    _validate(events.json(), inputs["RunEventsPage"], label="GET /runs/{id}/events")
    assert events.json()["events"], "an empty page would prove nothing"

    page = await user.get(f"/threads/{thread_id}/messages")
    _validate(page.json(), inputs["MessagePage"], label="GET /threads/{id}/messages")

    cancelled = await user.post(f"/runs/{run_id}/cancel")
    _validate(
        cancelled.json(), inputs["CancelRunResponse"], label="POST /runs/{id}/cancel"
    )

    capabilities = await user.get("/capabilities")
    _validate(
        capabilities.json(), inputs["CapabilitiesResponse"], label="GET /capabilities"
    )
    mcp = await user.get("/mcp/status")
    _validate(
        mcp.json(),
        {"type": "array", "items": inputs["MCPServerStatus"]},
        label="GET /mcp/status",
    )


async def test_auth_round_trip_validates(client: Any, inputs: dict[str, Any]) -> None:
    """``/auth/*`` bodies are the ones a login page touches first, and ``AuthUser`` is
    the type every screen renders — register, login, me, password, logout."""
    email = "codegen@example.test"
    registered = await client.post(
        f"{API}/auth/register", json={"email": email, "password": PW}
    )
    assert registered.status_code == 201, registered.text
    _validate(
        registered.json(), inputs["RegisterResponse"], label="POST /auth/register"
    )

    login = await client.post(
        f"{API}/auth/login", json={"email": email, "password": PW}
    )
    assert login.status_code == 200, login.text
    _validate(login.json(), inputs["LoginResponse"], label="POST /auth/login")

    def csrf() -> dict[str, str]:
        # Read at send time, not once after login: every authenticated auth response
        # re-mints the double-submit cookie (T3.4), so a token captured earlier is
        # stale by the next write and answers 403 for the wrong reason.
        return {"X-CSRF-Token": client.cookies["vanilla_csrf"]}

    me = await client.get(f"{API}/auth/me")
    _validate(me.json(), inputs["MeResponse"], label="GET /auth/me")

    changed = await client.post(
        f"{API}/auth/password",
        json={
            "current_password": PW,
            "new_password": "another-long-enough-passphrase",
        },
        headers=csrf(),
    )
    assert changed.status_code == 200, changed.text
    _validate(
        changed.json(), inputs["PasswordChangeResponse"], label="POST /auth/password"
    )

    logged_out = await client.post(f"{API}/auth/logout", json={}, headers=csrf())
    assert logged_out.status_code == 200, logged_out.text
    _validate(logged_out.json(), inputs["LogoutResponse"], label="POST /auth/logout")
