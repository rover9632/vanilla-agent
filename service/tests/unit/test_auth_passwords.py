"""Unit tests for app.auth.passwords (docs/plan.md T3.1).

The plan's gate names three things — right/wrong password, the parameter
upgrade path, and no plaintext in the stored hash. The module's ways to fail
*badly* are elsewhere, and they are what the rest of this file pins: a
corrupt row that reads to the user as "wrong password" forever, an OpenSSL
memory ceiling that was never passed (every production hash fails), a
comparison that quietly stops being constant-time, and an unknown-account
login that answers fast enough to time.

Cost-sensitive tests use weak-but-valid parameters (2 MiB, a few ms); the
defaults are exercised where the default itself is the subject, and asserted
as a policy floor rather than a stopwatch reading — a timing assertion here
would measure the machine, not the code.
"""

from __future__ import annotations

import ast
import hashlib
import hmac
import re
from pathlib import Path
from typing import Any

import pytest

from app.auth import passwords
from app.auth.passwords import (
    MAX_MEMORY_BYTES,
    MAX_P,
    MAX_PASSWORD_CHARS,
    MIN_SALT_BYTES,
    SALT_BYTES,
    PasswordDataError,
    PasswordInputError,
    PasswordRecord,
    ScryptParams,
)

# Two independent weak profiles: distinct from each other *and* from policy,
# so a "parameters are ignored" bug cannot cancel itself out.
WEAK = ScryptParams(n=1024, r=16, p=1, dklen=32)
OTHER = ScryptParams(n=2048, r=8, p=1, dklen=32)

PW = "Corr3ct-Hörse-π-π"


def _spy_scrypt(monkeypatch: pytest.MonkeyPatch, seen: list[dict[str, Any]]) -> None:
    """Replace ``hashlib.scrypt`` with a recorder returning a fixed-width
    digest, so call count and arguments become assertable facts."""

    def fake(data: bytes, **kwargs: Any) -> bytes:
        seen.append({"data": data, **kwargs})
        return b"\x11" * kwargs["dklen"]

    monkeypatch.setattr(passwords.hashlib, "scrypt", fake)


# --- scrypt profile: grammar, ceilings ---------------------------------------


def test_default_parameters_are_the_plan_policy() -> None:
    """§8.1 pins r/p/dklen; ``n`` is the project's 2**15 choice."""
    assert passwords.DEFAULT_PARAMS == ScryptParams(n=passwords.DEFAULT_N)
    assert passwords.DEFAULT_R == 16
    assert passwords.DEFAULT_P == 1
    assert passwords.DEFAULT_DKLEN == 32
    assert passwords.DEFAULT_PARAMS.memory_bytes == 64 * 2**20
    assert passwords.DEFAULT_PARAMS.n & (passwords.DEFAULT_PARAMS.n - 1) == 0


def test_default_memory_cost_is_in_the_accepted_band() -> None:
    """The floor is why ``n`` is 2**15 and not 2**10: 64 MiB sits above the
    smallest scrypt profile the OWASP guidance lists, and far below the
    ceiling a corrupt row could push us toward."""
    mem = passwords.DEFAULT_PARAMS.memory_bytes
    assert mem == 128 * passwords.DEFAULT_PARAMS.r * passwords.DEFAULT_PARAMS.n
    assert mem >= 32 * 2**20
    assert mem <= MAX_MEMORY_BYTES


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"n": 0}, "power of two"),
        ({"n": 1}, "power of two"),
        ({"n": 100}, "power of two"),
        ({"n": 3, "r": 1}, "power of two"),
        ({"r": 0}, "r must be"),
        ({"p": 0}, "p must be"),
        ({"p": MAX_P + 1}, "p must be"),
        ({"dklen": 8}, "dklen"),
        ({"dklen": 4096}, "dklen"),
        ({"n": 2**24, "r": 16}, "memory cost"),
    ],
    ids=[
        "n=0",
        "n=1",
        "n=100",
        "n=3",
        "r=0",
        "p=0",
        "p>max",
        "dklen=8",
        "dklen=big",
        "mem>max",
    ],
)
def test_unusable_parameter_sets_are_rejected(
    kwargs: dict[str, int], reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        ScryptParams(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "params",
    [
        WEAK,
        OTHER,
        ScryptParams(n=2, r=1, p=1, dklen=16),
        ScryptParams(n=2**17, r=8, p=1, dklen=32),
        passwords.DEFAULT_PARAMS,
    ],
    ids=["weak", "other", "minimum", "expensive", "policy"],
)
def test_profile_string_round_trips(params: ScryptParams) -> None:
    assert ScryptParams.parse(params.encode()) == params


def test_profile_string_shape_is_exact() -> None:
    assert WEAK.encode() == "scrypt$N=1024,r=16,p=1,dklen=32"
    assert passwords.DEFAULT_PARAMS.encode().startswith("scrypt$N=32768,")


@pytest.mark.parametrize(
    "alg",
    [
        "",
        "bcrypt$2b$12$xxxxxxxx",
        "argon2id$m=65536,t=3,p=4",
        "scrypt",
        "scrypt$",
        "scrypt$N=1024,r=16,p=1",  # dklen missing
        "SCRYPT$N=1024,r=16,p=1,dklen=32",  # our writer is lowercase
        "scrypt$n=1024,r=16,p=1,dklen=32",
        "scrypt$N=1024, r=16,p=1,dklen=32",  # no whitespace tolerance
        "scrypt$N=1k24,r=16,p=1,dklen=32",
        " scrypt$N=1024,r=16,p=1,dklen=32",
        "scrypt$N=0,r=16,p=1,dklen=32",  # structurally fine, unusable value
        f"scrypt$N=2,r=16,p={MAX_P + 1},dklen=32",
        f"scrypt$N={2**24},r=16,p=1,dklen=32",  # over the memory ceiling
    ],
)
def test_foreign_or_corrupt_profiles_are_not_guessed(alg: str) -> None:
    """Falling back to today's parameters would make a truncated or hand-edited
    ``pw_alg`` verify against the wrong cost — worse than refusing."""
    with pytest.raises(PasswordDataError):
        ScryptParams.parse(alg)


# --- hashing ------------------------------------------------------------------


def test_same_password_never_hashes_twice_alike() -> None:
    records = [passwords.hash_password(PW, params=WEAK) for _ in range(5)]
    assert len({r.pw_hash for r in records}) == 5
    assert len({r.pw_alg for r in records}) == 1  # policy is shared, salt is not


def test_explicit_salt_makes_the_record_deterministic() -> None:
    salt = bytes(range(SALT_BYTES))
    a = passwords.hash_password(PW, params=WEAK, salt=salt)
    b = passwords.hash_password(PW, params=WEAK, salt=salt)
    assert a == b
    assert a.pw_hash.startswith(f"{salt.hex()}$")


def test_longer_salt_is_accepted_and_self_describing() -> None:
    """Salt width is read off the record, not assumed, so raising
    ``SALT_BYTES`` later cannot invalidate rows already stored."""
    rec = passwords.hash_password(PW, params=WEAK, salt=bytes(64))
    assert len(rec.pw_hash.split("$")[0]) == 128
    assert passwords.verify_password(PW, rec)


def test_short_salt_is_refused() -> None:
    with pytest.raises(ValueError, match="salt"):
        passwords.hash_password(PW, params=WEAK, salt=b"too-short")


@pytest.mark.parametrize(
    "password",
    ["", "x" * (MAX_PASSWORD_CHARS + 1), "\ud800surrogate"],
    ids=["empty", "over-length", "lone-surrogate"],
)
def test_unusable_passwords_are_not_stored(password: str) -> None:
    with pytest.raises(PasswordInputError):
        passwords.hash_password(password, params=WEAK)


def test_input_bound_error_names_the_bound_not_the_password() -> None:
    secret = "z" * (MAX_PASSWORD_CHARS + 1)
    with pytest.raises(PasswordInputError) as excinfo:
        passwords.hash_password(secret, params=WEAK)
    assert secret not in str(excinfo.value)
    assert "at most" in str(excinfo.value)


def test_errors_stay_out_of_the_http_registry() -> None:
    """``app.core.errors`` owns the code→status vocabulary (its registry test
    enumerates every ``AppError`` subclass); a crypto helper raising one would
    make that pinned set depend on which modules happened to be imported."""
    from app.core.errors import AppError

    assert not issubclass(passwords.PasswordError, AppError)
    assert issubclass(PasswordInputError, ValueError)
    assert issubclass(PasswordDataError, RuntimeError)


def test_empty_password_says_so_without_a_kdf_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []
    _spy_scrypt(monkeypatch, calls)
    with pytest.raises(PasswordInputError, match="must not be empty"):
        passwords.hash_password("")
    assert calls == []


def test_at_the_cap_a_password_is_still_usable() -> None:
    """The bound is inclusive — an off-by-one would silently lock out a user
    whose passphrase happens to land exactly on the cap."""
    rec = passwords.hash_password("q" * MAX_PASSWORD_CHARS, params=WEAK)
    assert passwords.verify_password("q" * MAX_PASSWORD_CHARS, rec)


def test_record_columns_are_plain_text_safe() -> None:
    rec = passwords.hash_password(PW, params=WEAK)
    for value in (rec.pw_hash, rec.pw_alg):
        assert value.isascii()
        assert value.strip() == value
    assert rec.pw_hash.count("$") == 1
    salt_hex, digest_hex = rec.pw_hash.split("$")
    assert len(salt_hex) == 2 * SALT_BYTES
    assert len(digest_hex) == 2 * WEAK.dklen
    assert re.fullmatch(r"[0-9a-f]+", digest_hex)
    assert rec.params == WEAK


def test_encode_returns_columns_in_schema_order() -> None:
    rec = passwords.hash_password(PW, params=WEAK)
    assert rec.encode() == (rec.pw_hash, rec.pw_alg)


def test_stored_material_contains_no_plaintext_or_derivative() -> None:
    """The plan's "哈希不含明文" gate, taken past the literal: neither column,
    either encoding of the string, nor a fast digest of it may appear anywhere
    in what we write to ``users``."""
    rec = passwords.hash_password(PW, params=WEAK)
    blob = f"{rec.pw_hash}{rec.pw_alg}".lower()
    raw = PW.encode("utf-8")
    variants = {
        "raw": PW,
        "utf8-hex": raw.hex(),
        "reversed": PW[::-1],
        "sha256": hashlib.sha256(raw).hexdigest(),
        "sha512": hashlib.sha512(raw).hexdigest(),
        "first-word": PW.split("-")[0],
    }
    for name, value in variants.items():
        assert value.lower() not in blob, name
    # Neither half may be a fast digest of the password (someone swapping
    # scrypt for a single-shot hash would keep this test's shape identical).
    for half in rec.pw_hash.split("$"):
        as_bytes = bytes.fromhex(half)
        assert len(as_bytes) >= MIN_SALT_BYTES
        assert hashlib.sha256(raw).digest() != as_bytes
        assert hashlib.pbkdf2_hmac("sha256", raw, as_bytes[:16], 1, 32) != as_bytes


# --- verification: right / wrong ---------------------------------------------


@pytest.mark.parametrize(
    "params", [WEAK, OTHER, passwords.DEFAULT_PARAMS], ids=["weak", "other", "policy"]
)
def test_correct_password_verifies(params: ScryptParams) -> None:
    rec = passwords.hash_password(PW, params=params)
    assert passwords.verify_password(PW, rec) is True
    assert passwords.check_password(PW, rec).ok is True


@pytest.mark.parametrize(
    "wrong",
    [
        "corr3ct-hörse-π-π",  # case is part of the credential
        "Corr3ct-Hörse-π",  # prefix
        "Corr3ct-Hörse-π-π ",  # trailing space
        " Corr3ct-Hörse-π-π",
        "Corr3ct-Horse-n-n",
        "Corr3ct-Hörse-μ-π",
        PW + PW,
    ],
)
def test_near_misses_do_not_verify(wrong: str) -> None:
    rec = passwords.hash_password(PW, params=WEAK)
    assert passwords.verify_password(wrong, rec) is False
    assert passwords.check_password(wrong, rec).ok is False


@pytest.mark.parametrize(
    ("candidate", "stored", "expected"),
    [
        ("a\x00b", "a\x00b", True),  # scrypt is bytes-based: no C-string truncation
        ("a\x00", "a\x00b", False),  # a NUL prefix is not the whole credential
        ("ab", "a\x00b", False),
        ("a", "a", True),
        ("é\nπ", "é\nπ", True),  # newline and non-ASCII survive the round trip
        ("é\nπ ", "é\nπ", False),  # and are not trimmed on the way in
        ("  ", "  ", True),
    ],
)
def test_nul_and_whitespace_are_content_not_boundaries(
    candidate: str, stored: str, expected: bool
) -> None:
    """The last row is deliberate: whitespace-only is a *weak* credential, but
    strength policy belongs to registration (§8.11) — this module owns only
    what is structurally unusable, and must not silently judge the rest."""
    rec = passwords.hash_password(stored, params=WEAK)
    assert passwords.verify_password(candidate, rec) is expected


@pytest.mark.parametrize(
    "password",
    ["", "x" * (MAX_PASSWORD_CHARS + 1), "\ud800surrogate"],
    ids=["empty", "over-length", "lone-surrogate"],
)
def test_unusable_inputs_are_a_mismatch_not_a_crash(
    password: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Login answers 401, not 500, and pays no KDF cost for input the write
    side could never have stored (same three bounds, enforced there), so
    "mismatch" is always the truthful answer."""
    rec = passwords.hash_password(PW, params=WEAK)
    calls: list[dict[str, Any]] = []
    _spy_scrypt(monkeypatch, calls)
    assert passwords.verify_password(password, rec) is False
    assert calls == []


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("plain", "pw_hash"),
        ("upper", "pw_hash"),
        ("short-salt", "salt is shorter"),
        ("short-digest", "dklen"),
        ("empty-digest", "pw_hash"),  # the grammar wants >=1 hex char
        ("extra-part", "pw_hash"),
        ("non-hex", "pw_hash"),
        ("odd-salt-length", "not valid hex"),
        ("odd-digest-length", "not valid hex"),
    ],
)
def test_malformed_records_fail_loudly_rather_than_as_wrong_password(
    field: str, reason: str
) -> None:
    """The distinction that keeps accounts recoverable: a bad row is a 5xx the
    operator sees, not a user told "wrong password" forever."""
    good = passwords.hash_password(PW, params=WEAK)
    salt_hex, digest_hex = good.pw_hash.split("$")
    pw_hash = {
        "plain": "abcdef0123456789" * 2,  # no separator at all
        "upper": f"{salt_hex.upper()}${digest_hex}",
        "short-salt": f"{salt_hex[:8]}${digest_hex}",
        "short-digest": f"{salt_hex}${digest_hex[:-8]}",
        "empty-digest": f"{salt_hex}$",
        "extra-part": f"{salt_hex}${digest_hex}${digest_hex}",
        "non-hex": f"{'zz' * MIN_SALT_BYTES}${digest_hex}",
        # odd length passes the character class but is not decodable
        "odd-salt-length": f"{salt_hex[:-1]}${digest_hex}",
        "odd-digest-length": f"{salt_hex}${digest_hex[:-1]}",
    }[field]
    rec = PasswordRecord(pw_hash=pw_hash, pw_alg=good.pw_alg)
    with pytest.raises(PasswordDataError, match=reason):
        passwords.verify_password(PW, rec)


def test_foreign_algorithm_column_and_missing_columns_are_named() -> None:
    good = passwords.hash_password(PW, params=WEAK)
    with pytest.raises(PasswordDataError, match="pw_alg"):
        passwords.check_password(
            PW, PasswordRecord(pw_hash=good.pw_hash, pw_alg="bcrypt")
        )
    for bad_hash, bad_alg in (("", good.pw_alg), (good.pw_hash, "")):
        with pytest.raises(PasswordDataError, match="missing or empty"):
            PasswordRecord(pw_hash=bad_hash, pw_alg=bad_alg)  # type: ignore[arg-type]
    with pytest.raises(PasswordDataError, match="missing or empty"):
        PasswordRecord(pw_hash=None, pw_alg=good.pw_alg)  # type: ignore[arg-type]


def test_digest_length_must_match_the_declared_dklen() -> None:
    """A row whose halves are individually fine but mutually inconsistent is
    the classic partial-write signature; it must not read as "no match"."""
    rec = passwords.hash_password(PW, params=ScryptParams(n=1024, r=16, p=1, dklen=48))
    tampered = PasswordRecord(
        pw_hash=rec.pw_hash, pw_alg=ScryptParams(n=1024, r=16, p=1, dklen=32).encode()
    )
    with pytest.raises(PasswordDataError, match="dklen"):
        passwords.verify_password(PW, tampered)


def test_data_errors_never_echo_stored_material() -> None:
    """§8: whatever the route renders, the exception text must not carry hash
    material — the row is the sensitive half, not the guess."""
    rec = passwords.hash_password(PW, params=WEAK)
    tampered = PasswordRecord(pw_hash="not-a-hash", pw_alg=rec.pw_alg)
    with pytest.raises(PasswordDataError) as excinfo:
        passwords.verify_password(PW, tampered)
    assert tampered.pw_hash not in str(excinfo.value)
    assert PW not in str(excinfo.value)


# --- the parameter upgrade path ----------------------------------------------


def test_legacy_row_still_verifies_and_is_flagged() -> None:
    """The reason parameters are recorded instead of assumed: a policy bump
    must not invalidate a single account."""
    legacy = passwords.hash_password(PW, params=WEAK)
    assert passwords.needs_rehash(legacy) is True
    check = passwords.check_password(PW, legacy)
    assert (check.ok, check.needs_rehash) == (True, True)


def test_upgrade_rewrites_the_row_without_changing_the_password() -> None:
    legacy = passwords.hash_password(PW, params=WEAK)
    check = passwords.check_password(PW, legacy)
    assert check.ok and check.needs_rehash
    # What T3.2 does inside the login transaction:
    upgraded = passwords.hash_password(PW)
    assert upgraded.pw_alg == passwords.DEFAULT_PARAMS.encode()
    assert upgraded.pw_hash != legacy.pw_hash
    assert passwords.verify_password(PW, upgraded) is True
    assert passwords.needs_rehash(upgraded) is False
    assert passwords.check_password("wrong-on-purpose", upgraded).ok is False
    # The old row keeps working until the write lands (and after a rollback).
    assert passwords.verify_password(PW, legacy) is True


def test_current_policy_row_needs_no_rehash() -> None:
    rec = passwords.hash_password(PW)
    assert passwords.needs_rehash(rec) is False
    assert passwords.check_password(PW, rec) == passwords.PasswordCheck(
        ok=True, needs_rehash=False
    )


def test_rehash_flag_describes_the_row_not_the_attempt() -> None:
    """Documented semantics: the flag reports stored-format health, so a failed
    guess against a legacy row still reports it. Callers re-hash only on
    ``ok and needs_rehash``."""
    legacy = passwords.hash_password(PW, params=OTHER)
    check = passwords.check_password("not the password", legacy)
    assert (check.ok, check.needs_rehash) == (False, True)
    assert passwords.needs_rehash(legacy) is True


def test_dklen_change_is_also_an_upgrade() -> None:
    wide = passwords.hash_password(PW, params=ScryptParams(n=1024, r=16, p=1, dklen=64))
    assert passwords.verify_password(PW, wide) is True
    assert passwords.needs_rehash(wide) is True


def test_needs_rehash_on_a_corrupt_row_raises() -> None:
    with pytest.raises(PasswordDataError):
        passwords.needs_rehash(
            PasswordRecord(
                pw_hash="00" * SALT_BYTES, pw_alg="scrypt$N=9,r=1,p=1,dklen=32"
            )
        )


# --- guards on the two things that silently rot ------------------------------


def test_maxmem_is_passed_above_the_memory_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSSL's default ceiling (32 MiB) is below our own cost, so without an
    explicit ``maxmem`` every production hash raises "memory limit exceeded" —
    a platform limit that would otherwise look like broken crypto."""
    calls: list[dict[str, Any]] = []
    _spy_scrypt(monkeypatch, calls)
    passwords.hash_password(PW)
    assert len(calls) == 1
    call = calls[0]
    assert call["maxmem"] > passwords.DEFAULT_PARAMS.memory_bytes
    assert call["n"] == passwords.DEFAULT_PARAMS.n
    assert call["r"] == passwords.DEFAULT_PARAMS.r
    assert call["p"] == passwords.DEFAULT_PARAMS.p
    assert call["dklen"] == passwords.DEFAULT_PARAMS.dklen
    assert len(call["salt"]) == SALT_BYTES
    assert call["data"] == PW.encode("utf-8")


def test_platform_refusal_is_not_reported_as_a_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An OpenSSL refusal is our configuration problem; surfacing it as
    "wrong password" would send the user at their own keyboard."""

    def refuse(*args: Any, **kwargs: Any) -> bytes:
        raise ValueError("[digital envelope routines] memory limit exceeded")

    monkeypatch.setattr(passwords.hashlib, "scrypt", refuse)
    rec = PasswordRecord(
        pw_hash=f"{'00' * SALT_BYTES}${'11' * 32}", pw_alg=WEAK.encode()
    )
    with pytest.raises(PasswordDataError, match="memory limit"):
        passwords.verify_password(PW, rec)


def test_digests_are_compared_constant_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """The plan's constant-time gate, pinned structurally: exactly one
    comparison, through ``hmac.compare_digest``, on fixed-width digests — and
    never on the password itself."""
    _spy_scrypt(monkeypatch, [])
    comparisons: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        comparisons.append((a, b))
        return real(a, b)

    monkeypatch.setattr(passwords.hmac, "compare_digest", spy)
    rec = PasswordRecord(
        pw_hash=f"{'00' * SALT_BYTES}${'11' * 32}", pw_alg=WEAK.encode()
    )
    assert passwords.verify_password(PW, rec) is True
    assert len(comparisons) == 1
    left, right = comparisons[0]
    assert isinstance(left, bytes) and isinstance(right, bytes)
    assert len(left) == len(right) == WEAK.dklen
    assert PW.encode("utf-8") not in (left, right)


def test_unknown_account_login_pays_the_same_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Open registration makes the unknown-user branch a public endpoint; a
    fast answer there is an account-enumeration oracle (T3.2 calls this)."""
    calls: list[dict[str, Any]] = []
    _spy_scrypt(monkeypatch, calls)
    assert passwords.verify_missing_user(PW) is False
    assert len(calls) == 1
    assert calls[0]["data"] == PW.encode("utf-8")
    assert calls[0]["n"] == passwords.DEFAULT_PARAMS.n
    assert len(calls[0]["salt"]) == SALT_BYTES
    assert passwords.verify_missing_user(PW) is False
    assert len(calls) == 2
    assert calls[0]["salt"] != calls[1]["salt"]


def test_unknown_account_branch_costs_work_for_any_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even input the write side would reject must land on the "we did the
    work" branch, so the branch itself is not a timing signal."""
    calls: list[dict[str, Any]] = []
    _spy_scrypt(monkeypatch, calls)
    assert passwords.verify_missing_user("") is False
    assert passwords.verify_missing_user("x" * (MAX_PASSWORD_CHARS + 1)) is False
    assert len(calls) == 2
    assert all(call["data"] == passwords._MISSING_USER_PASSWORD for call in calls)


# --- dependency discipline ----------------------------------------------------


def test_module_imports_only_stdlib_and_app_core() -> None:
    """§1.2 / ADR-007: the crypto stays in the stdlib. If someone reaches for
    passlib or bcrypt, this fails and the conversation happens in review."""
    source = Path(passwords.__file__).read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {
        "__future__",
        "dataclasses",
        "hashlib",
        "hmac",
        "re",
        "secrets",
        "typing",
        "app",
    }
    assert imported & {"passlib", "bcrypt", "argon2", "cryptography"} == set()
