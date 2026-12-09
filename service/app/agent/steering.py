"""Mid-run guidance: the read side of §7's `/threads/{id}/steer` (docs/plan.md T8.6).

A **steer** is a user message written while a run is live. It is not a second run
(§7's one-active-run-per-thread rule stands and `RunAssembler.submit` still refuses a
concurrent one), and it is not an interrupt (nothing waits for it, and `interrupt` is
about a *decision the human owes the agent*, not information the human volunteers). It is
an ordinary `message` row — `role='user'`, `run_id` set to the run being steered, and one
text part carrying :data:`app.db.messages.STEER_MARKER_KEY` so readers can tell it from the
turn that opened the run.

Being a row is the whole design. §4 makes the rows the truth, so a steering note:

* survives the process that accepted it — a run resumed after a restart reads its
  history from the rows and finds the note there, with no queue to rebuild;
* needs no new table, column, or migration;
* is visible to the user in exactly one place — the transcript, where they wrote it;
* and is *idempotent* under the same `client_msg_id` key as any other message (§7), so a
  retried POST cannot inject one instruction twice.

What is *not* a row is the interesting part: **which rows this run has already read**. That
is a live fact about one task's in-memory context, so it lives here, in this object, and it
dies with the task. The durable half of "was my note adopted" is the `message.steered` frame
the loop emits when it injects, and the durable half of "what did the model see" is the
history itself — the two agree because this class reads rows from the same repository
:func:`app.agent.assembly` renders the run's history from.

The cursor rule
---------------
:class:`SteerQueue` returns user rows of one run with ``seq > watermark`` and advances the
watermark to the highest seq it returned. Seeding matters more than the advance:

* a **fresh** run seeds at the seq of the user row that opened it, so that row is not
  re-injected as a note to itself;
* a **resumed** run seeds at the highest seq of the history rows it was just handed — those
  rows *include* any note written before the crash, and the whole point of storing notes as
  rows is that the rebuild already carried them. A watermark of 0 would inject them twice:
  once from the history, once from the queue, and the model would read the same instruction
  as two disagreements.

``seq`` is thread-gapless and monotonic (invariant #2), so "above the watermark" is a
correct and complete predicate for "arrived after the run was assembled" — no claim step,
no `consumed` flag, no second writer touching the row.

The bounds
----------
Both numbers below are recomputed against one principle, not remembered from this machine:
a steering note is a *sentence about the task in hand*, so its size is bounded by what one
turn of guidance is worth, and the number in flight is bounded so that one boundary's
injection cannot outrun the context budget T13.2's compaction will own. If that milestone
raises or lowers the window, these bounds move with it.
"""

from __future__ import annotations

from typing import Final

from app.agent import loop
from app.agent.context import render_history
from app.core.principal import Principal
from app.db.messages import MessageRepo, is_steer

#: The run-side read: how many notes one turn boundary is allowed to inject.
#:
#: Sized to "everything a person can say between two turns of one run", which is a small
#: number, and deliberately a *batch* rather than one: a human who types three clarifications
#: while a tool runs means one thing, and injecting them in three separate turns would make
#: the model answer the oldest one first and notice the newest one last.
#:
#: A boundary that drains fewer notes than exist leaves the rest above the watermark for the
#: next boundary, so this is a throughput bound, never a dropped message.
STEERS_PER_BOUNDARY: Final = 8

#: The write-side bound on queued (not yet read) notes per run; the endpoint owns it, the
#: queue reads up to it, and the two agree because both name this constant.
#:
#: Past this the answer is a refusal that names the run, not a silent eviction: dropping a
#: note the user believes they sent is worse than telling them the run has not caught up.
MAX_QUEUED_STEERS: Final = 8

#: How long one steering note may be.
#:
#: Deliberately far below :data:`app.agent.assembly.MAX_CONTENT_CHARS` (100 000), which is
#: the bound on *opening a turn*: a first message can legitimately be a document, and a note
#: added while the agent is mid-task cannot be — it is a correction, not a brief, and eight
#: of them at the turn's own limit would crowd out the conversation they are meant to steer.
#: A caller with a long correction is not being silenced: `MAX_CONTENT_CHARS` still applies
#: to the next turn, and refusing here with the number named says so.
MAX_STEER_CHARS: Final = 4000


#: The batch element is the **seam's** type, declared once in :mod:`app.agent.loop`, not a
#: local twin: two same-named dataclasses are two types, and a queue returning its own would be
#: structurally incompatible with the very protocol it implements (pyright caught exactly this).
#: Re-exported here because this module builds the objects and its tests read them.
#:
#: ``content`` — the field that matters — is **not** the payload's raw text but what
#: :func:`app.agent.context.render_history` makes of the row, which is the only way the note a
#: live run injects and the same note a later run replays from its rows are the same bytes.
SteerMessage = loop.SteerMessage


def steer_content(row) -> str | None:
    """The model-visible content of one stored row, or ``None`` if it renders to nothing.

    One row goes through the same renderer the whole history uses rather than a local
    shortcut, so a rule added there (a file part becoming a ``<file …/>`` tag, a malformed
    part being dropped) applies to steering the day it lands instead of never.
    """
    rendered = render_history([row])
    for message in rendered.messages:
        return message.content or None
    return None


class SteerQueue:
    """The run's unread notes: :class:`app.agent.loop.SteerSource`, DB-backed.

    Holds no lock and claims nothing. The loop is the only reader of one run's queue
    (invariant #1) and it asks at its own boundaries, so "who consumed this note" has one
    answer by construction: this object's watermark, in this task's memory.

    Failure posture: a read that raises travels to the loop, which classifies it like any
    other collaborator failure (``internal_error`` with the run row terminal). Swallowing it
    into "no notes" would be the quieter bug — the user was told their note was stored, and
    a queue that reports nothing on a broken database is a queue that loses instructions
    without saying so.
    """

    def __init__(
        self,
        messages: MessageRepo,
        principal: Principal,
        run_id: str,
        *,
        watermark: int = 0,
        limit: int = STEERS_PER_BOUNDARY,
    ) -> None:
        self._messages = messages
        self._principal = principal
        self._run_id = run_id
        self._watermark = watermark
        self._limit = limit
        #: Notes seen and skipped because they were not labelled as steering (see
        #: :meth:`take`). Counts a wiring surprise, never a user-visible condition.
        self.skipped = 0

    @property
    def watermark(self) -> int:
        """Highest message ``seq`` this queue has already handed to the run."""
        return self._watermark

    async def take(self) -> tuple[SteerMessage, ...]:
        """Notes above the watermark, oldest first, advancing it past everything read.

        Everything read is consumed — including a row that rendered to nothing. Leaving a
        malformed note below the watermark would re-read it at every boundary forever.
        """
        rows = await self._messages.list_run_user_messages(
            self._principal, self._run_id, after_seq=self._watermark, limit=self._limit
        )
        if not rows:
            return ()
        batch: list[SteerMessage] = []
        for row in rows:
            self._watermark = max(self._watermark, row.seq)
            if row.role != "user" or not is_steer(row):
                # A user row of this run that did not come from `/steer`: today there is
                # none (the originating row sits at or below the watermark), so this branch
                # is the guard against tomorrow's writer, not a live path. Injecting it
                # would be a guess about what it is; treating it as unread forever would
                # stall the queue.
                self.skipped += 1
                continue
            content = steer_content(row)
            if content is None:
                self.skipped += 1
                continue
            batch.append(SteerMessage(message_id=row.id, content=content))
        return tuple(batch)

    async def count_queued(self) -> int:
        """Notes for this run that no boundary has read yet (the endpoint's bound).

        Measured as **rows above the last turn the run took**, not against this object's
        watermark: an accepted POST that races a finished run has no queue left to ask, and
        a per-process counter would restart at zero for every resumed run and let one run
        hold twice its bound.

        The predicate counts user rows of this run whose seq is above the run's newest
        assistant or tool row — i.e. notes written after the last turn was taken. It can
        over-count by one boundary's worth (notes the in-flight turn has already injected
        but whose turn has not yet produced a row), which is the safe direction: a refusal
        that is briefly too eager tells the user to wait, while a bound that is too loose
        lets one run grow its own context without limit.
        """
        return await self._messages.count_steers_pending(
            self._principal, self._run_id, marked_only=True
        )
