"""Tests for the operator CLIs in scripts/ (docs/plan.md T3.3, §7).

These are run the way an operator runs them: `sys.executable scripts/<name>.py`
in a subprocess, against a real migrated database, checking stdout, stderr and
the exit code. Importing them as modules would prove less and would also be
impossible without replicating their `sys.path` bootstrap.

Two properties are pinned harder than the happy paths, because §13-D3 makes
these scripts the security boundary rather than a convenience:

* **`users.status` and the quota columns change only here.** The service has no
  such code path (asserted in test_db_users_sessions.py), and every change goes
  through one transaction *with* its audit row — so an intervention without
  evidence is not expressible.
* **No credential leaves the database.** `pw_hash`/`pw_alg` must appear in no
  stdout, in any mode, including `--json`; that is why the scripts project an
  explicit column whitelist instead of `SELECT *`.

Hermetic by construction: every invocation passes `--database`, which skips the
deployment environment entirely, so these tests never read the repo's `.env`
(and never need a provider key — see the test that asserts exactly that).
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from app.auth.registration import RegistrationPolicy, RegistrationService
from app.auth.sessions import SessionService
from app.db.migrate import migrate_database
from app.db.sqlite import SqliteDatabase, open_connection

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
SERVICE = REPO_ROOT / "service"

EMAILS = ("ada@example.test", "spam@example.test", "carol@example.test")
PW = "a-passphrase-long-enough"
IP = "203.0.113.7"
#: The policy a well-behaved deployment would use; generous windows so these
#: tests exercise the CLI rather than the rate limiter.
POLICY = RegistrationPolicy(
    open=True,
    per_ip_hourly=100,
    per_ip_daily=100,
    default_max_concurrent_runs=1,
    default_daily_token_budget=200_000,
)

# Columns a CLI may print. Anything else is a leak by accident.
ALLOWED_USER_KEYS = {
    "id",
    "email",
    "status",
    "max_concurrent_runs",
    "daily_token_budget",
    "created_at",
    "last_login_at",
    "register_ip",
    "live_sessions",
}


@dataclass(frozen=True)
class Seeded:
    path: Path
    token: str


@pytest.fixture
async def seeded(tmp_path: Path) -> AsyncIterator[Seeded]:
    """A migrated database with three registered accounts, one logged in."""
    path = tmp_path / "vanilla.db"
    migrate_database(path)
    db = SqliteDatabase.open(path)
    try:
        registration = RegistrationService(db)
        for email in EMAILS:
            await registration.register(email, PW, policy=POLICY, ip=IP)
        sessions = SessionService(db, ttl_s=3600)
        issued = await sessions.login(EMAILS[0], PW)
        assert await sessions.resolve(issued.token) is not None
    finally:
        await db.close()
    yield Seeded(path=path, token=issued.token)


def run(
    script: str, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Invoke a CLI the way an operator does, with a minimal environment."""
    environment = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        **(env or {}),
    }
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args],
        check=False,  # exit codes ARE the assertion
        capture_output=True,
        text=True,
        cwd=str(SERVICE),
        env=environment,
        timeout=60,
    )


def query(path: Path, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    conn = open_connection(path, readonly=True)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def audit(path: Path, action: str) -> list[sqlite3.Row]:
    return query(
        path,
        "SELECT user_id, target, detail_json, ip FROM audit_log WHERE action = ?"
        " ORDER BY id",
        (action,),
    )


def status_of(path: Path, email: str) -> str:
    return query(path, "SELECT status FROM users WHERE email = ?", (email,))[0][
        "status"
    ]


def quota_of(path: Path, email: str) -> tuple[int, int]:
    row = query(
        path,
        "SELECT max_concurrent_runs, daily_token_budget FROM users WHERE email = ?",
        (email,),
    )[0]
    return int(row["max_concurrent_runs"]), int(row["daily_token_budget"])


# --- list_users ----------------------------------------------------------------


@pytest.mark.parametrize(
    "script", ["list_users.py", "disable_user.py", "set_user_quota.py"]
)
def test_help_is_usable_and_names_the_flags(script: str) -> None:
    result = run(script, "--help")
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout
    assert "--database" in result.stdout  # the common flag every script has


def test_list_users_prints_a_readable_table(seeded: Seeded) -> None:
    result = run("list_users.py", "--database", str(seeded.path))
    assert result.returncode == 0, result.stderr
    assert "EMAIL" in result.stdout and "STATUS" in result.stdout
    for email in EMAILS:
        assert email in result.stdout
    assert "active" in result.stdout
    assert "3 account(s)" in result.stdout


def test_list_users_reports_live_sessions(seeded: Seeded) -> None:
    """The column an operator reads first after an incident: is this account
    actually connected right now?"""
    result = run("list_users.py", "--database", str(seeded.path), "--json")
    payload = json.loads(result.stdout)
    by_email = {row["email"]: row for row in payload["users"]}
    assert by_email[EMAILS[0]]["live_sessions"] == 1
    assert by_email[EMAILS[1]]["live_sessions"] == 0


def test_list_users_filters_before_limiting(seeded: Seeded) -> None:
    result = run(
        "list_users.py",
        "--database",
        str(seeded.path),
        "--status",
        "disabled",
        "--json",
    )
    assert json.loads(result.stdout)["users"] == []

    one = run("list_users.py", "--database", str(seeded.path), "--limit", "1")
    assert "1 account(s), showing the newest 1" in one.stdout

    named = run(
        "list_users.py", "--database", str(seeded.path), "--email", EMAILS[1], "--json"
    )
    users = json.loads(named.stdout)["users"]
    assert [u["email"] for u in users] == [EMAILS[1]]


def test_no_credential_leaves_the_database(seeded: Seeded) -> None:
    """The CLI's own privacy guarantee, checked against the real stored values."""
    stored = query(seeded.path, "SELECT pw_hash, pw_alg FROM users LIMIT 1")[0]
    outputs = [
        run("list_users.py", "--database", str(seeded.path)),
        run("list_users.py", "--database", str(seeded.path), "--json"),
        run("disable_user.py", "--database", str(seeded.path), "--email", EMAILS[1]),
        run(
            "disable_user.py",
            "--database",
            str(seeded.path),
            "--email",
            EMAILS[1],
            "--json",
        ),
        run(
            "set_user_quota.py",
            "--database",
            str(seeded.path),
            "--email",
            EMAILS[2],
            "--daily-token-budget",
            "1",
            "--json",
        ),
    ]
    for result in outputs:
        blob = result.stdout + result.stderr
        assert "pw_hash" not in blob
        assert "pw_alg" not in blob
        assert stored["pw_hash"] not in blob
        assert stored["pw_alg"] not in blob
        assert PW not in blob


def test_json_output_carries_only_whitelisted_columns(seeded: Seeded) -> None:
    payload = json.loads(
        run("list_users.py", "--database", str(seeded.path), "--json").stdout
    )
    assert set(payload) == {"database", "users"}
    assert payload["database"] == str(seeded.path)
    for user in payload["users"]:
        assert set(user) == ALLOWED_USER_KEYS


def test_a_missing_database_is_a_named_error(tmp_path: Path) -> None:
    result = run("list_users.py", "--database", str(tmp_path / "absent.db"))
    assert result.returncode == 2
    assert "database not found" in result.stderr


def test_no_provider_credential_is_needed_for_ops(seeded: Seeded) -> None:
    """An emergency disable runs from a shell that has no .env and no
    OPENAI_API_KEY: the tool needs a database, not a model."""
    result = run("list_users.py", "--database", str(seeded.path))
    assert result.returncode == 0, result.stderr
    assert "OPENAI_API_KEY" not in result.stdout + result.stderr


def test_the_deployment_environment_is_used_without_a_database_flag(
    seeded: Seeded,
) -> None:
    """DATABASE_PATH is the anchor (§11): no `--database`, no provider key
    needed in the environment beyond what the CLI validates."""
    result = run(
        "list_users.py",
        "--no-dotenv",
        env={
            "DATABASE_PATH": str(seeded.path),
            "OPENAI_API_KEY": "dummy-for-cli-tests",
        },
    )
    assert result.returncode == 0, result.stderr
    assert EMAILS[0] in result.stdout


# --- disable_user --------------------------------------------------------------


def test_disable_flips_status_and_writes_one_audit_row(seeded: Seeded) -> None:
    result = run(
        "disable_user.py",
        "--database",
        str(seeded.path),
        "--email",
        EMAILS[1],
        "--reason",
        "bulk signups from one host",
    )
    assert result.returncode == 0, result.stderr
    assert f"{EMAILS[1]} -> disabled" in result.stdout
    assert status_of(seeded.path, EMAILS[1]) == "disabled"

    rows = audit(seeded.path, "user_disabled")
    assert len(rows) == 1
    detail = json.loads(rows[0]["detail_json"])
    assert detail["status"] == "disabled"
    assert detail["previous"] == "active"
    assert detail["reason"] == "bulk signups from one host"
    assert detail["sessions_live"] == 0  # this account never logged in
    # `target` is the id, not the address: the trail stays joinable but an
    # operator grepping the log does not get a list of emails for free.
    assert (
        rows[0]["target"]
        == query(seeded.path, "SELECT id FROM users WHERE email = ?", (EMAILS[1],))[0][
            "id"
        ]
    )


def test_disable_is_idempotent_and_writes_no_duplicate_row(seeded: Seeded) -> None:
    first = run("disable_user.py", "--database", str(seeded.path), "--email", EMAILS[1])
    second = run(
        "disable_user.py", "--database", str(seeded.path), "--email", EMAILS[1]
    )
    assert first.returncode == 0 and second.returncode == 0
    assert len(audit(seeded.path, "user_disabled")) == 1
    assert "nothing changed" in second.stdout


def test_enable_restores_the_account(seeded: Seeded) -> None:
    run("disable_user.py", "--database", str(seeded.path), "--email", EMAILS[1])
    result = run(
        "disable_user.py",
        "--database",
        str(seeded.path),
        "--email",
        EMAILS[1],
        "--enable",
        "--reason",
        "false positive",
    )
    assert result.returncode == 0
    assert status_of(seeded.path, EMAILS[1]) == "active"
    rows = audit(seeded.path, "user_enabled")
    assert len(rows) == 1
    assert json.loads(rows[0]["detail_json"])["previous"] == "disabled"
    assert json.loads(rows[0]["detail_json"])["reason"] == "false positive"


def test_disabling_a_logged_in_account_records_the_sessions_it_cuts(
    seeded: Seeded,
) -> None:
    """The CLI does not delete sessions; it reports how many it cut off, which
    is the number an operator needs for "did that actually stop them?"."""
    result = run(
        "disable_user.py",
        "--database",
        str(seeded.path),
        "--email",
        EMAILS[0],
        "--json",
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["changed"] is True
    assert payload["sessions_live"] == 1
    # The row still exists — resolution is what refuses it (§8.2/T3.2).
    assert query(seeded.path, "SELECT COUNT(*) AS n FROM sessions")[0]["n"] == 1


async def test_the_disabled_accounts_live_session_stops_resolving(
    seeded: Seeded,
) -> None:
    run("disable_user.py", "--database", str(seeded.path), "--email", EMAILS[0])
    db = SqliteDatabase.open(seeded.path)
    try:
        sessions = SessionService(db, ttl_s=3600)
        assert await sessions.resolve(seeded.token) is None
    finally:
        await db.close()


def test_unknown_target_is_a_named_failure(seeded: Seeded) -> None:
    # set_user_quota gets a knob here so the usage check passes and the lookup
    # is what fails: a missing argument is reported before a missing account.
    attempts = (
        ("disable_user.py", "--email", "nobody@example.test"),
        (
            "set_user_quota.py",
            "--email",
            "nobody@example.test",
            "--daily-token-budget",
            "1",
        ),
    )
    for attempt in attempts:
        result = run(attempt[0], "--database", str(seeded.path), *attempt[1:])
        assert result.returncode == 2, attempt
        assert "no account matches" in result.stderr
    assert status_of(seeded.path, EMAILS[0]) == "active"


def test_exactly_one_identifier_is_required(seeded: Seeded) -> None:
    neither = run("disable_user.py", "--database", str(seeded.path))
    assert neither.returncode == 2
    assert "exactly one" in neither.stderr

    both = run(
        "disable_user.py",
        "--database",
        str(seeded.path),
        "--email",
        EMAILS[1],
        "--user-id",
        "019b-dead-beef",
    )
    assert both.returncode == 2


def test_lookup_by_id_works_too(seeded: Seeded) -> None:
    ident = query(seeded.path, "SELECT id FROM users WHERE email = ?", (EMAILS[2],))[0][
        "id"
    ]
    result = run(
        "disable_user.py", "--database", str(seeded.path), "--user-id", ident, "--json"
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["changed"] is True
    assert status_of(seeded.path, EMAILS[2]) == "disabled"


# --- set_user_quota ------------------------------------------------------------


def test_quota_change_lands_with_before_and_after_evidence(seeded: Seeded) -> None:
    result = run(
        "set_user_quota.py",
        "--database",
        str(seeded.path),
        "--email",
        EMAILS[1],
        "--max-concurrent-runs",
        "4",
        "--daily-token-budget",
        "50000",
        "--reason",
        "trusted user",
    )
    assert result.returncode == 0, result.stderr
    assert quota_of(seeded.path, EMAILS[1]) == (4, 50_000)
    assert "200000 -> 50000" in result.stdout

    rows = audit(seeded.path, "user_quota_changed")
    assert len(rows) == 1
    detail = json.loads(rows[0]["detail_json"])
    assert detail["before"] == {"max_concurrent_runs": 1, "daily_token_budget": 200_000}
    assert detail["after"] == {"max_concurrent_runs": 4, "daily_token_budget": 50_000}
    assert detail["reason"] == "trusted user"


def test_one_knob_at_a_time_leaves_the_other_alone(seeded: Seeded) -> None:
    result = run(
        "set_user_quota.py",
        "--database",
        str(seeded.path),
        "--email",
        EMAILS[1],
        "--daily-token-budget",
        "0",
    )
    assert result.returncode == 0, result.stderr
    assert quota_of(seeded.path, EMAILS[1]) == (1, 0)  # 0 headroom is a valid stop


def test_quota_change_needs_a_knob_and_valid_values(seeded: Seeded) -> None:
    nothing = run(
        "set_user_quota.py", "--database", str(seeded.path), "--email", EMAILS[1]
    )
    assert nothing.returncode == 2
    assert "nothing to change" in nothing.stderr

    for bad in (
        ("--max-concurrent-runs", "0"),
        ("--max-concurrent-runs", "-1"),
        ("--daily-token-budget", "-1"),
    ):
        result = run(
            "set_user_quota.py",
            "--database",
            str(seeded.path),
            "--email",
            EMAILS[1],
            *bad,
        )
        assert result.returncode == 2, result.stdout
        assert "must be" in result.stderr
    # Nothing was written by any of the refusals.
    assert quota_of(seeded.path, EMAILS[1]) == (1, 200_000)
    assert audit(seeded.path, "user_quota_changed") == []


def test_a_failed_quota_change_writes_no_partial_row(seeded: Seeded) -> None:
    """One transaction for the change and its audit row: an invalid value must
    not leave the account moved with no evidence attached."""
    result = run(
        "set_user_quota.py",
        "--database",
        str(seeded.path),
        "--email",
        EMAILS[1],
        "--daily-token-budget",
        "-5",
    )
    assert result.returncode == 2
    assert quota_of(seeded.path, EMAILS[1]) == (1, 200_000)
    assert (
        query(seeded.path, "SELECT COUNT(*) AS n FROM audit_log")[0]["n"]
        == len(EMAILS) + 1  # the three registrations plus one login
    )


def test_cli_errors_never_leak_a_traceback(seeded: Seeded) -> None:
    """Usage errors are meant to be read, not debugged: exit 2, and a message —
    never a stack trace an operator has to scroll past."""
    for args in (
        ("disable_user.py", "--database", str(seeded.path)),
        (
            "disable_user.py",
            "--database",
            str(seeded.path),
            "--email",
            "nobody@example.test",
        ),
        ("set_user_quota.py", "--database", str(seeded.path), "--email", EMAILS[1]),
        ("list_users.py", "--database", str(seeded.path), "--status", "banned"),
    ):
        result = run(*args)
        assert result.returncode == 2, args
        assert "Traceback" not in result.stderr
        assert result.stderr.strip(), args
        assert "error" in result.stderr.lower(), args
        # argparse prints a usage block plus one error line, and the block's
        # height is terminal-width driven; a traceback would be dozens of lines
        # and would not contain a single `error:` line at the end.
        assert len(result.stderr.strip().splitlines()) <= 6, result.stderr


def test_the_whole_trail_reads_as_one_story(seeded: Seeded) -> None:
    """Register → login → disable → quota → enable, as an operator would see it
    after an abuse report: every step present, in order, attributable."""
    run(
        "disable_user.py",
        "--database",
        str(seeded.path),
        "--email",
        EMAILS[1],
        "--reason",
        "abuse",
    )
    run(
        "set_user_quota.py",
        "--database",
        str(seeded.path),
        "--email",
        EMAILS[1],
        "--daily-token-budget",
        "0",
        "--reason",
        "frozen pending review",
    )
    run(
        "disable_user.py",
        "--database",
        str(seeded.path),
        "--email",
        EMAILS[1],
        "--enable",
        "--reason",
        "cleared",
    )
    actions = [
        row["action"]
        for row in query(seeded.path, "SELECT action FROM audit_log ORDER BY id")
    ]
    assert actions == [
        "user_registered",
        "user_registered",
        "user_registered",
        "login",
        "user_disabled",
        "user_quota_changed",
        "user_enabled",
    ]
    detail: Any = json.loads(
        query(
            seeded.path, "SELECT detail_json FROM audit_log ORDER BY id DESC LIMIT 1"
        )[0]["detail_json"]
    )
    assert detail["reason"] == "cleared"
