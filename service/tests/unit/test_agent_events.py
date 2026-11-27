"""The event vocabulary is wire format (docs/plan.md T4.4, §4 + note 2).

Two guards, both cheap and both preventing a specific silent failure:

* **value set frozen** — the web reducer and ``make gen-ts`` (T5.3) match on
  :attr:`EventType`'s *value*, so changing one renames a public signal; the
  list below is §4's table copied verbatim and a test fails on any addition,
  removal, or respelling;
* **``NAME = "value"`` declaration form** — a bare member list under ``StrEnum``
  produces an enum whose values do not correspond to the wire names, and T5.3's
  JSON-Schema union would come out empty ("看起来能跑"的那个失败)。
"""

from __future__ import annotations

import re

import pytest

from app.agent.events import EventType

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
    "subagent.started",
    "subagent.finished",
    "context.compacted",
    "usage",
    "error",
    "heartbeat",
}

DOTTED_LOWER = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$")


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
