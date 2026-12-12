"""The event vocabulary and envelope are wire format (docs/plan.md T4.4/T5.1, §4).

The enum guards, cheap and each preventing a specific silent failure:

* **value set frozen** — the web reducer and ``make gen-ts`` (T5.3) match on
  :attr:`EventType`'s *value*, so changing one renames a public signal; the
  list below is §4's table copied verbatim and a test fails on any addition,
  removal, or respelling;
* **``NAME = "value"`` declaration form** — a bare member list under ``StrEnum``
  produces an enum whose values do not correspond to the wire names, and T5.3's
  JSON-Schema union would come out empty ("看起来能跑"的那个失败)。

and the guards :class:`app.agent.events.Event` needs now that the envelope has
landed (T5.1): its key list, its JSON shape, and the independence of ``seq`` from
``cursor`` are what a reducer and ``make gen-ts`` both read, so they are pinned
here rather than discovered by a client in the field.
"""

from __future__ import annotations

import json
import re

import pytest
from pydantic import ValidationError

from app.agent.events import (
    Event,
    EventType,
    SubagentFinishedPayload,
    SubagentStartedPayload,
)

# §4's published list, verbatim. Add a member here only together with the
# frontend reducer that consumes it and a docs/architecture.md line.
PUBLISHED: set[str] = {
    "run.started",
    "run.status",
    "run.finished",
    "run.failed",
    "run.cancelled",
    "message.started",
    "text.delta",
    "thinking.delta",
    "message.completed",
    # T8.6: §7's /steer note entering the model's next request. The row is the durable
    # fact and this frame is the boundary fact; neither substitutes for the other.
    "message.steered",
    "tool_call.started",
    "tool_call.args_delta",
    "tool_call.completed",
    "tool_call.failed",
    "permission.requested",
    "permission.resolved",
    "interrupt.raised",
    "interrupt.resolved",
    "hook.started",
    "hook.finished",
    "hook.blocked",
    # Declared with M5's vocabulary and made *live* by T10.3: the two frames a parent
    # authors about a delegation. Adding a value here is the three-piece checklist in this
    # file's header — a reducer case, docs/architecture.md §6.2's row, and this set.
    "subagent.started",
    "subagent.finished",
    "context.compacted",
    "usage",
    "error",
    "heartbeat",
}

DOTTED_LOWER = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$")

#: A timestamp with an explicit offset, so `ts` serialization is asserted rather
#: than left to whatever the machine's local zone happens to be.
TS = "2026-01-01T00:00:00+00:00"


def test_values_are_exactly_the_published_set() -> None:
    assert {event.value for event in EventType} == PUBLISHED


def test_every_member_is_declared_with_its_wire_value() -> None:
    """The §4 note-2 form: ``NAME = "value"`` — so a member's ``.value`` is a
    dotted lowercase wire name and never the Python identifier."""
    for member in EventType:
        assert DOTTED_LOWER.match(member.value), member
        assert member.value != member.name, member
        assert member.value == member.value.lower(), member


def test_no_aliases_and_names_are_unique() -> None:
    names = [member.name for member in EventType]
    values = [member.value for member in EventType]
    assert len(set(names)) == len(names) == len(set(values))


@pytest.mark.parametrize("value", sorted(PUBLISHED))
def test_each_wire_name_resolves(value: str) -> None:
    """The direction a client actually travels: a wire name must map back to a
    member, or the SSE ``event:`` field is untypable."""
    assert EventType(value).value == value


# ---------------------------------------------------------------------------
# The envelope (§4's `Event`, landed with T5.1)
# ---------------------------------------------------------------------------

#: §4's field list, in declaration order: T5.3 generates TypeScript from it, and
#: the SSE ``data:`` object a client reads has exactly these keys.
ENVELOPE_FIELDS: list[str] = [
    "v",
    "seq",
    "cursor",
    "ts",
    "thread_id",
    "run_id",
    "source_run_id",
    "type",
    "payload",
]


def make_event(**overrides: object) -> Event:
    body: dict[str, object] = {
        "seq": 1,
        "cursor": 42,
        "ts": TS,
        "thread_id": "0196b0aa-0000-7000-8000-000000000001",
        "run_id": "0196b0aa-0000-7000-8000-000000000002",
        "type": EventType.TEXT_DELTA,
        "payload": {"text": "hi"},
    }
    body.update(overrides)
    return Event(**body)  # type: ignore[arg-type]


def test_envelope_keys_are_the_published_set_in_order() -> None:
    assert list(Event.model_fields) == ENVELOPE_FIELDS


def test_json_shape_is_stable_for_a_reducer() -> None:
    """The wire object a client parses: versioned, enum-as-value, and the key set
    never depends on which fields happen to be set (``source_run_id`` is null, not
    absent — T5.4's reducer reads one shape, not two)."""
    body = json.loads(make_event().model_dump_json())
    assert set(body) == set(ENVELOPE_FIELDS)
    assert body["v"] == 1
    assert body["type"] == "text.delta"
    assert body["source_run_id"] is None
    assert body["ts"].startswith("2026-01-01T00:00:00")


def test_coordinates_are_positive_and_the_two_axes_are_independent() -> None:
    """§3 invariant #2, as a type: ``seq`` is run-local and ``cursor`` is the
    global rowid, so a client deduplicates on ``(run_id, seq)`` and resumes on
    ``cursor``. Two events with the same ``seq`` are normal; the same ``cursor``
    twice would be a different (impossible) fact."""
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        make_event(seq=0)
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        make_event(cursor=0)
    a = make_event(run_id="r1", seq=1, cursor=7)
    b = make_event(run_id="r2", seq=1, cursor=8)
    assert a != b and a.seq == b.seq


def test_the_envelope_is_frozen_and_closed() -> None:
    """Frozen because a frame that mutates after encoding is a frame the client and
    the log disagree about. Closed because an unknown key means a producer and this
    model drifted apart, and silence here would ship it."""
    event = make_event()
    with pytest.raises(ValidationError):
        event.payload = {}  # type: ignore[misc]
    with pytest.raises(ValidationError):
        make_event(visible_to_admins=True)  # type: ignore[call-arg]


def test_a_wire_name_from_the_future_does_not_decode() -> None:
    """The skip-and-log path lives in :mod:`app.agent.sse`; the envelope itself is
    strict, so that path is the only way an unknown type can be tolerated."""
    with pytest.raises(ValidationError):
        make_event(type="some.future.event")


# ---------------------------------------------------------------------------
# The delegation payloads (T10.3)
# ---------------------------------------------------------------------------


def test_a_started_frame_names_the_child_it_opens() -> None:
    payload = SubagentStartedPayload(
        run_id="child-1", agent="reader", call_id="call_1", depth=1, max_turns=8
    )
    assert payload.model_dump() == {
        "run_id": "child-1",
        "agent": "reader",
        "call_id": "call_1",
        "depth": 1,
        "max_turns": 8,
        "deadline_s": None,
    }
    # Both optional fields are optional for real: a caller outside a provider turn has no
    # call id, and a spawn path that computed no bound has no deadline to report.
    bare = SubagentStartedPayload(run_id="c", agent="reader", depth=1, max_turns=4)
    assert bare.call_id is None and bare.deadline_s is None


def test_a_started_frame_has_no_beyond_the_depth_the_spawn_path_allows() -> None:
    """``depth`` is the walked level, so it can be 1 or 2 and never 0.

    The field answers "whose children are these", and a frame claiming the user's own run was
    delegated by someone would be the spawn path lying about a budget it enforces elsewhere.
    """
    with pytest.raises(ValidationError):
        SubagentStartedPayload(run_id="c", agent="reader", depth=-1, max_turns=4)
    with pytest.raises(ValidationError):
        SubagentStartedPayload(run_id="c", agent="reader", depth=1, max_turns=0)


def test_a_finished_frame_needs_its_status() -> None:
    """The ending is the frame's whole point, so it is required rather than inferable from
    ``code is None`` — the same reason ``interrupt.resolved`` carries its ``status``."""
    with pytest.raises(ValidationError):
        # ``model_validate`` rather than the constructor: the claim is "the field is required",
        # and a constructor call missing it is a type error before it is a runtime one.
        SubagentFinishedPayload.model_validate({"run_id": "c", "agent": "reader"})
    payload = SubagentFinishedPayload(
        run_id="c",
        agent="reader",
        status="timeout",
        code="spawn_timeout",
        waited_ms=500,
    )
    assert payload.turns == 0 and payload.total_tokens == 0


def test_a_finished_frame_refuses_the_reports_other_endings() -> None:
    """``refused``/``unavailable`` describe delegations that never started, so they have no
    finished frame — and the enum is what stops the spawn path from inventing one."""
    for status in ("refused", "unavailable"):
        with pytest.raises(ValidationError):
            SubagentFinishedPayload.model_validate(
                {"run_id": "c", "agent": "reader", "status": status}
            )


def test_the_delegation_payloads_are_frozen_and_closed() -> None:
    for model in (SubagentStartedPayload, SubagentFinishedPayload):
        assert model.model_config.get("extra") == "forbid"
        assert model.model_config.get("frozen") is True
