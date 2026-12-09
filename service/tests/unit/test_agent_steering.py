"""T8.6's read side: `message` rows as a steering queue (docs/plan.md §7, `/steer`).

Three claims are tested here, and each is a failure mode the design could have taken:

* **Notes are rows.** Nothing in this module keeps a queue in memory, so a note written
  before a crash is found by the run that resumes — and the watermark that makes that true
  is tested rather than asserted in a comment.
* **The cursor consumes.** A queue that returned the same note at every boundary would make
  the model read one instruction repeatedly, which reads as the user disagreeing with
  themselves; a queue that skipped without advancing would re-read a malformed row forever.
* **The bytes match the renderer.** The content injected into a live context is what
  :func:`app.agent.context.render_history` makes of the row, so "what the model was told
  while streaming" and "what a later run replays from the log" cannot drift for a steered
  history either (§4's identity rule, which is what makes replay worth trusting).

The repository behind all of it is real (a temp DB): a fake repo would let
:meth:`app.db.messages.MessageRepo.list_run_user_messages`'s `after_seq` predicate go untested,
and that predicate is the whole queue.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.agent.context import render_history
from app.agent.model import ModelMessage
from app.agent.steering import (
    MAX_QUEUED_STEERS,
    MAX_STEER_CHARS,
    STEERS_PER_BOUNDARY,
    SteerMessage,
    SteerQueue,
    steer_content,
)
from app.core.principal import Principal
from app.db.messages import (
    Message,
    MessageRepo,
    PartInput,
    is_steer,
    steer_text_part_payload,
)
from app.db.migrate import migrate_database
from app.db.runs import RunRepo
from app.db.sqlite import SqliteDatabase, open_connection
from app.db.threads import ThreadRepo

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[SqliteDatabase]:
    """The same shape as every other repo-level module: migrated file, two seeded users,
    one database per test."""
    path = tmp_path / "vanilla.db"
    migrate_database(path)
    conn = open_connection(path)
    try:
        conn.execute("BEGIN")
        for uid in ("u1", "u2"):
            conn.execute(
                "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
                " daily_token_budget, created_at) VALUES (?, ?, 'h', 's', 1, 1000, ?)",
                (uid, f"{uid}@example.test", TS),
            )
        conn.commit()
    finally:
        conn.close()
    database = SqliteDatabase.open(path)
    try:
        yield database
    finally:
        await database.close()


async def seeded(db: SqliteDatabase, *, new_thread: bool = False) -> tuple[str, str]:
    """A thread plus one active run — the rows a `/steer` write needs to satisfy both foreign
    keys (`message.run_id → run.id`, `message.thread_id → thread.id`).

    ``new_thread`` is for the tests that need a *second* run: a message row cannot point at a
    run of another thread, so a cross-run case has to own its own thread too.
    """
    thread = await ThreadRepo(db).create(U1, model="m", permission_mode="default")
    run = await RunRepo(db).create(
        U1, thread.id, model="m", max_turns=5, config_version=1
    )
    if not new_thread:
        assert thread.id
    return thread.id, run.id


async def add(
    repo: MessageRepo,
    thread_id: str,
    *,
    role: str,
    text: str,
    run_id: str | None,
    marked: bool = False,
    client_msg_id: str | None = None,
) -> str:
    payload = steer_text_part_payload(text) if marked else {"text": text}
    message, created = await repo.append(
        U1,
        thread_id,
        role=role,
        parts=[PartInput(type="text", payload=payload)],
        run_id=run_id,
        client_msg_id=client_msg_id,
    )
    assert created
    return message.id


# —— the label ——


async def test_the_label_is_the_only_row_difference(db: SqliteDatabase) -> None:
    """A note and a turn are the same role, the same part type and the same run. The payload
    key is the *whole* distinction, so it is the thing a reader must be able to test."""
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    turn = await add(messages, thread_id, role="user", text="go", run_id=run_id)
    note = await add(
        messages, thread_id, role="user", text="left", run_id=run_id, marked=True
    )

    plain = await messages.get(U1, thread_id, turn)
    marked = await messages.get(U1, thread_id, note)
    assert isinstance(plain, Message) and isinstance(marked, Message)
    assert not is_steer(plain) and is_steer(marked)
    assert plain.role == marked.role == "user"
    assert plain.run_id == marked.run_id == run_id


async def test_marking_does_not_change_what_the_model_is_sent(
    db: SqliteDatabase,
) -> None:
    """The label must be invisible to the provider. Had the renderer treated an unknown
    payload key as content (or dropped the part), adding `/steer` would have rewritten every
    existing user turn — the cheapest way to break prompt caching and history replay at once."""
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    await add(messages, thread_id, role="user", text="plain words", run_id=run_id)
    await add(
        messages,
        thread_id,
        role="user",
        text="plain words",
        run_id=run_id,
        marked=True,
    )
    rows: list[Message] = await messages.list(U1, thread_id)
    rendered = render_history(rows).messages
    assert rendered[0] == rendered[1] == ModelMessage.user("plain words")


# —— the queue ——


async def test_only_notes_above_the_watermark_are_read(db: SqliteDatabase) -> None:
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    origin = await add(messages, thread_id, role="user", text="go", run_id=run_id)
    queue = SteerQueue(messages, U1, run_id, watermark=1)
    assert await queue.take() == (), "the origin row sits at the watermark"

    await add(
        messages, thread_id, role="user", text="hurry", run_id=run_id, marked=True
    )
    batch = await queue.take()
    assert [item.content for item in batch] == ["hurry"]
    assert batch[0].message_id != origin
    assert queue.watermark == 2, "the cursor sits on the row it read"


async def test_a_read_note_is_never_returned_again(db: SqliteDatabase) -> None:
    """Consumption, not peeking: the loop asks at every boundary, and a second delivery of
    one note would be the model reading the same instruction as a repeated disagreement."""
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    await add(messages, thread_id, role="user", text="go", run_id=run_id)
    await add(messages, thread_id, role="user", text="once", run_id=run_id, marked=True)
    queue = SteerQueue(messages, U1, run_id, watermark=1)

    assert [item.content for item in await queue.take()] == ["once"]
    assert await queue.take() == ()
    assert await queue.take() == ()


async def test_the_origin_row_is_not_a_note_to_itself(db: SqliteDatabase) -> None:
    """Watermark seeding's reason to exist. Seeded at 0 the queue would re-inject the message
    that opened the run, and the model would see the user ask twice in one turn."""
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    await add(messages, thread_id, role="user", text="go", run_id=run_id)
    queue = SteerQueue(messages, U1, run_id, watermark=0)

    batch = await queue.take()
    assert batch == (), "an unmarked user row is not a note"
    assert queue.skipped == 1, "and it is counted, not silently forgotten"


async def test_a_resumed_run_does_not_replay_its_queued_notes(
    db: SqliteDatabase,
) -> None:
    """The cross-restart case (invariant #4, §7's `/steer`): the note is a row, so
    `render_history` already handed it to the resumed run. A queue seeded below it would
    inject the same note twice — the failure this milestone was most likely to ship, and the
    reason the watermark is a *row position* rather than a counter."""
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    await add(messages, thread_id, role="user", text="go", run_id=run_id)
    await add(messages, thread_id, role="assistant", text="thinking", run_id=run_id)
    await add(
        messages, thread_id, role="user", text="hurry", run_id=run_id, marked=True
    )

    rows = await messages.list(U1, thread_id)
    history = render_history(rows).messages
    assert ModelMessage.user("hurry") in history, "the rebuild carried the note"

    queue = SteerQueue(messages, U1, run_id, watermark=rows[-1].seq)
    assert await queue.take() == ()
    assert queue.skipped == 0


async def test_the_runs_own_rows_do_not_eat_the_batch(db: SqliteDatabase) -> None:
    """The queue's read filters `role='user'` in SQL, and this is why that is not a micro-optimization.

    A boundary reads at most ``STEERS_PER_BOUNDARY`` rows. If the scan returned the run's own
    assistant and tool rows too, a turn that wrote more rows than the batch size would be
    skipped entirely and the note waiting behind it would be delivered **a turn late** — a delay
    no test would ever attribute to the filter, because both answers are eventually correct.
    """
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    await add(messages, thread_id, role="user", text="go", run_id=run_id)
    # More non-user rows than the batch holds, all above the watermark, then the note.
    for _ in range(STEERS_PER_BOUNDARY + 2):
        await add(messages, thread_id, role="assistant", text="thinking", run_id=run_id)
        await add(messages, thread_id, role="tool", text="result", run_id=run_id)
    await add(
        messages, thread_id, role="user", text="read me now", run_id=run_id, marked=True
    )
    queue = SteerQueue(messages, U1, run_id, watermark=1)

    batch = await queue.take()
    assert [item.content for item in batch] == ["read me now"], (
        "the note was starved by rows the queue cannot use"
    )
    assert queue.skipped == 0, "and none of them counted as an unreadable note"


async def test_notes_are_returned_oldest_first_and_bounded(db: SqliteDatabase) -> None:
    """One boundary drains a batch in the order it was typed, capped so a burst cannot make
    the next request consist only of interruptions."""
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    await add(messages, thread_id, role="user", text="go", run_id=run_id)
    for index in range(STEERS_PER_BOUNDARY + 3):
        await add(
            messages,
            thread_id,
            role="user",
            text=f"note {index}",
            run_id=run_id,
            marked=True,
        )
    queue = SteerQueue(messages, U1, run_id, watermark=1)

    first = await queue.take()
    assert [item.content for item in first] == [
        f"note {index}" for index in range(STEERS_PER_BOUNDARY)
    ]
    second = await queue.take()
    assert [item.content for item in second] == [
        f"note {index}" for index in range(STEERS_PER_BOUNDARY, STEERS_PER_BOUNDARY + 3)
    ], "the overflow waits for the next boundary; nothing is dropped"


async def test_a_blank_note_is_consumed_not_stuck(db: SqliteDatabase) -> None:
    """A row that renders to nothing must still advance the cursor. Leaving it below the
    watermark would make every later boundary read it again, forever — a stall caused by the
    one row nobody can see."""
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    await add(messages, thread_id, role="user", text="go", run_id=run_id)
    await add(messages, thread_id, role="user", text="", run_id=run_id, marked=True)
    await add(messages, thread_id, role="user", text="real", run_id=run_id, marked=True)
    queue = SteerQueue(messages, U1, run_id, watermark=1)

    batch = await queue.take()
    assert [item.content for item in batch] == ["real"]
    assert queue.skipped == 1
    assert await queue.take() == ()


async def test_another_users_run_yields_no_notes(db: SqliteDatabase) -> None:
    """§8.2's predicate: the read is scoped by the run's owner, so a foreign run id is the
    empty answer rather than somebody's transcript."""
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    await add(messages, thread_id, role="user", text="go", run_id=run_id)
    await add(
        messages, thread_id, role="user", text="secret", run_id=run_id, marked=True
    )
    queue = SteerQueue(messages, U2, run_id, watermark=0)

    assert await queue.take() == ()


async def test_notes_of_another_run_are_not_read(db: SqliteDatabase) -> None:
    """The queue is per-run by `message.run_id`, not per-thread: a note that missed its run
    (queued at the last boundary) belongs to that run's history, not to the next run's
    injection point."""
    messages = MessageRepo(db)
    thread_id, first = await seeded(db)
    await add(messages, thread_id, role="user", text="go", run_id=first)
    await add(
        messages, thread_id, role="user", text="missed", run_id=first, marked=True
    )
    other_thread, second = await seeded(db, new_thread=True)
    await add(messages, other_thread, role="user", text="open", run_id=second)
    await add(
        messages, other_thread, role="user", text="mine", run_id=second, marked=True
    )
    # Run two's queue sees only rows stamped with it — the first run's note is not its input.
    queue = SteerQueue(messages, U1, second, watermark=0)
    assert [item.content for item in await queue.take()] == ["mine"]


# —— the injected bytes ——


async def test_injected_content_is_the_renderers_own_output(
    db: SqliteDatabase,
) -> None:
    """The live injection and the replayed history must be the same bytes; this pins it at the
    level of one row rather than hoping the two paths agree."""
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    text = "use `curl`, not python"
    await add(messages, thread_id, role="user", text="go", run_id=run_id)
    note_id = await add(
        messages, thread_id, role="user", text=text, run_id=run_id, marked=True
    )

    queue = SteerQueue(messages, U1, run_id, watermark=1)
    (batch,) = await queue.take()
    assert batch.message_id == note_id
    row = await messages.get(U1, thread_id, note_id)
    assert row is not None
    assert batch.content == render_history([row]).messages[0].content == text


async def test_content_of_an_unrenderable_row_is_none(db: SqliteDatabase) -> None:
    """The helper's own contract: nothing to send is ``None``, not ``""`` — the queue needs
    the difference to tell "skip this row" from "send an empty turn".

    Empty rather than blank-but-spaceful on purpose: `render_history`'s user branch keeps any
    non-empty string, so `""` is the row that renders to nothing at all.
    """
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    blank = await add(
        messages, thread_id, role="user", text="", run_id=run_id, marked=True
    )
    row = await messages.get(U1, thread_id, blank)
    assert row is not None
    assert steer_content(row) is None
    assert is_steer(row), "the label survives; it is the *content* that is empty"


def test_message_is_the_loops_shape() -> None:
    """The seam's dataclass carries what both the injection and the frame need — an id and the
    content — and nothing else. Extra fields here would be prompt content in an event."""
    item = SteerMessage(message_id="m1", content="x")
    assert (item.message_id, item.content) == ("m1", "x")
    with pytest.raises(TypeError):
        SteerMessage(message_id="m1", content="x", extra=1)  # type: ignore[call-arg]


# —— the bound ——


async def test_pending_count_counts_unread_notes_only(db: SqliteDatabase) -> None:
    """The endpoint's bound has to count *unread* notes: once a turn has been taken, the
    earlier notes are in the conversation and a queue that never drains would lock a long run
    out of further guidance."""
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    await add(messages, thread_id, role="user", text="go", run_id=run_id)
    assert await messages.count_steers_pending(U1, run_id) == 0
    await add(messages, thread_id, role="user", text="a", run_id=run_id, marked=True)
    await add(messages, thread_id, role="user", text="b", run_id=run_id, marked=True)
    assert await messages.count_steers_pending(U1, run_id) == 2

    # A turn is taken: both notes are now behind it, so the queue is empty again.
    await add(messages, thread_id, role="assistant", text="answer", run_id=run_id)
    await add(messages, thread_id, role="tool", text="result", run_id=run_id)
    assert await messages.count_steers_pending(U1, run_id) == 0

    await add(messages, thread_id, role="user", text="c", run_id=run_id, marked=True)
    assert await messages.count_steers_pending(U1, run_id) == 1


async def test_pending_count_ignores_unmarked_rows(db: SqliteDatabase) -> None:
    """The turn that opened the run is a user row above no assistant row — counting it would
    make every run start with one note already queued."""
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    await add(messages, thread_id, role="user", text="go", run_id=run_id)
    assert await messages.count_steers_pending(U1, run_id, marked_only=True) == 0
    assert await messages.count_steers_pending(U1, run_id, marked_only=False) == 1


async def test_pending_count_is_owner_scoped(db: SqliteDatabase) -> None:
    messages = MessageRepo(db)
    thread_id, run_id = await seeded(db)
    await add(messages, thread_id, role="user", text="go", run_id=run_id)
    await add(messages, thread_id, role="user", text="a", run_id=run_id, marked=True)
    assert await messages.count_steers_pending(U2, run_id) == 0


async def test_the_bounds_are_stated_in_rows(db: SqliteDatabase) -> None:
    """Not a behavior test so much as a guard on the numbers: the queue drains at most
    ``STEERS_PER_BOUNDARY`` and the endpoint refuses past ``MAX_QUEUED_STEERS``, and if those
    two ever disagree the queue could hold more than the endpoint will accept (or less, which
    is a silently smaller product)."""
    from app.agent.assembly import MAX_CONTENT_CHARS

    assert STEERS_PER_BOUNDARY <= MAX_QUEUED_STEERS, (
        "the queue could hold more than one boundary drains, so notes would lag a turn behind"
    )
    assert MAX_QUEUED_STEERS * MAX_STEER_CHARS < MAX_CONTENT_CHARS, (
        "a full queue of notes must stay smaller than the one message that opened the run"
    )


async def test_list_requires_a_positive_limit(db: SqliteDatabase) -> None:
    messages = MessageRepo(db)
    _, run_id = await seeded(db)
    with pytest.raises(ValueError, match="limit"):
        await messages.list_run_user_messages(U1, run_id, limit=0)
