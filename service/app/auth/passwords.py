"""Password hashing and verification for ``users`` (docs/plan.md T3.1, §8.1).

stdlib only — ``hashlib.scrypt``, which is memory-hard and needs no new
dependency. Adding passlib/bcrypt here would buy nothing (§1.2's
"framework-free" rule is about not delegating our own contracts to a
library, and this contract is small enough to own).

Two columns, one record
-----------------------
``migrations/0001_init.sql`` splits the stored material exactly the way this
module does::

    users.pw_alg   "scrypt$N=32768,r=16,p=1,dklen=32"  -> parameters (policy)
    users.pw_hash  "<salt_hex>$<digest_hex>"           -> per-hash material

The split is why the parameter-upgrade path works at all: a row is
self-describing, so a password hashed under old parameters still verifies,
and :func:`needs_rehash` can see that it *should not have to*. The salt
travels with the digest because it is per-hash, not policy — an ops CLI
should be able to grep ``pw_alg`` for "who is still on the old parameters"
without parsing every hash. The two halves are only ever handed around as a
:class:`PasswordRecord`, because a digest paired with parameters that did not
produce it is the one way this layout could be corrupted (both repo write
paths — T3.3 registration, T3.2 upgrade-on-login — take the record).

Parameter policy
----------------
§8.1 fixes ``r=16, p=1, dklen=32``; ``n`` is ours. ``DEFAULT_N = 2**15`` puts
the memory cost at ``128·r·N`` = 64 MiB, comfortably inside the scrypt band
the OWASP password-storage guidance treats as acceptable (its listed minimum
is ``N=2**15, r=8``, i.e. 32 MiB) while keeping a login well below the point
where the request is the slowest thing in the process. ``n`` is a power of
two because scrypt says so, not for our benefit.

Raising the cost later is a one-line change to :data:`DEFAULT_PARAMS`; no
migration, no lockout — every account re-hashes itself on its next successful
login (T3.2), and :func:`needs_rehash` is the signal. ``TODO(T13.x)``:
revalidate the strength floor and the login-path cost against the deployed
host before public exposure; this module intentionally measures nothing.

maxmem is not optional
----------------------
OpenSSL's own memory ceiling defaults to 32 MiB and it counts more than the
``128·r·N`` cost vector, so ``hashlib.scrypt`` with our defaults raises
``ValueError: memory limit exceeded`` unless ``maxmem`` is passed explicitly
above the theoretical cost. :func:`_derive` always passes it. A deploy that
reaches OpenSSL's limit *despite* the headroom fails as
:class:`PasswordDataError` (loud, server-side) rather than as a login that "just
doesn't match" — silent credential failure for a configuration problem is the
worst possible outcome for the account owner.

Input bounds
------------
The candidate password is used as-is: UTF-8 encoded, **not** stripped,
**not** case-folded, **not** Unicode-normalized, **not** pre-hashed. Every
one of those is a place where two different strings would become the same
credential (and pre-hashing with SHA-256 would move the length handling out
of scrypt's cost function for no gain — bcrypt needs it, scrypt does not).

Three inputs are refused: empty (an account with no password is an open
door), longer than :data:`MAX_PASSWORD_CHARS` (scrypt's setup cost is linear
in the password, so an unbounded body field is a cheap CPU amplifier), and
anything that cannot be encoded as UTF-8 (a JSON body may carry a lone
surrogate, and ``str.encode`` would raise from inside the crypto path).
The cap is enforced on the *write* side, so no stored hash can depend on a
rejected input: on the verify side the same three cases return ``False``,
which is therefore always correct and can never lock anyone out.

Out of scope here (next TODOs): the ``users``/``sessions`` repos and the
cookie lifecycle (T3.2/T3.3), minimum-length and composition policy (a
registration-prompt decision, §8.11 — this module only knows what is
*unusable*, which is not the same question), and the login/register rate
buckets (T3.4). One coupling to keep in mind when those land: the HTTP body
limit on a password field must be a *subset* of these bounds — a route that
accepts 4096 characters and then hands them here fails with a 400 nobody can
explain, and a route that truncates silently changes the credential.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from typing import Final

ALGORITHM: Final = "scrypt"

#: §8.1 pins these three; only ``n`` is a project decision.
DEFAULT_R: Final = 16
DEFAULT_P: Final = 1
DEFAULT_DKLEN: Final = 32
DEFAULT_N: Final = 2**15

#: Per-hash salt width. 16 bytes is far past "unique per user" by birthday
#: arithmetic, and it is what a stored hash must carry for the record to be
#: re-derivable; :data:`MIN_SALT_BYTES` is the accept-side floor.
SALT_BYTES: Final = 16
MIN_SALT_BYTES: Final = 16

#: Write-side input bounds (see "Input bounds" in the module docstring).
MAX_PASSWORD_CHARS: Final = 1024

#: Digest widths we will store and accept. 32 bytes is the policy; the band
#: exists so a recorded ``dklen`` that is obviously not ours fails loudly.
MIN_DKLEN: Final = 16
MAX_DKLEN: Final = 64

#: Ceilings on *stored* parameters. A row can only reach these through our
#: own write path or through corruption, but verify must not be able to be
#: *asked* (by a hand-edited row, a restored backup, a bad merge) to allocate
#: a cost we never chose. ``MAX_MEMORY_BYTES`` is above any scrypt setting
#: this project would adopt — past a few hundred MiB the marginal security per
#: unit of memory degrades well before the hash is the bottleneck.
MAX_MEMORY_BYTES: Final = 1 * 2**30
MAX_P: Final = 8

#: Slack on top of ``2×`` the theoretical cost when :func:`_derive` states its
#: ceiling. OpenSSL counts more than the ``128·r·N`` vector and defaults to a
#: 32 MiB limit (module docstring); the number caps what it *may* use, so
#: slack here costs nothing at runtime.
MAXMEM_HEADROOM: Final = 2**20

# pw_alg grammar: exact, anchored, lowercase, no whitespace tolerance. Our own
# writer produces this shape; anything else is corruption, not a variant.
_ALG_RE = re.compile(r"^scrypt\$N=([0-9]+),r=([0-9]+),p=([0-9]+),dklen=([0-9]+)$")
_HASH_RE = re.compile(r"^([0-9a-f]+)\$([0-9a-f]+)$")


class PasswordError(Exception):
    """Base for this module's failures.

    Deliberately **not** ``AppError`` subclasses: :mod:`app.core.errors` owns
    the HTTP envelope vocabulary — its T0.3 registry test pins the exact
    class→(code, status) set, and that set grows in one file, not from inside
    a crypto helper. The auth service (T3.2/T3.3) translates these; the two
    leaves below carry ``ValueError``/``RuntimeError`` so an unmapped one still
    reads as a programming error rather than a bare ``Exception``.
    """


class PasswordInputError(PasswordError, ValueError):
    """The candidate password is structurally unusable as a *stored*
    credential (empty, over :data:`MAX_PASSWORD_CHARS`, not UTF-8 encodable).

    Raised only on the write side, and only as a backstop: registration
    validates its body before getting here. The route maps it to 400.
    """


class PasswordDataError(PasswordError, RuntimeError):
    """The **stored** password material cannot be used: malformed, truncated,
    inconsistent with its own declared parameters, or over a cost ceiling.

    Server-side on purpose (the route maps it to 500). "Your password is
    wrong" and "this account's hash is unreadable" must not look alike in the
    log — but they *do* look alike to the caller, because the login route
    answers both with the generic §7 credential failure. Messages never echo
    hash material.
    """


@dataclass(frozen=True)
class ScryptParams:
    """A complete scrypt cost description — everything needed to re-derive
    a digest, except the salt and the password, which live in ``pw_hash``."""

    n: int = DEFAULT_N
    r: int = DEFAULT_R
    p: int = DEFAULT_P
    dklen: int = DEFAULT_DKLEN

    def __post_init__(self) -> None:
        # Values, not types: pyright owns the types, and a row with n=0 or a
        # 4 GiB memory cost must fail here rather than inside hashlib.
        if self.n < 2 or self.n & (self.n - 1):
            raise ValueError("scrypt n must be a power of two >= 2")
        if self.r < 1:
            raise ValueError("scrypt r must be >= 1")
        if self.p < 1 or self.p > MAX_P:
            raise ValueError(f"scrypt p must be in 1..{MAX_P}")
        if not MIN_DKLEN <= self.dklen <= MAX_DKLEN:
            raise ValueError(f"scrypt dklen must be in {MIN_DKLEN}..{MAX_DKLEN}")
        if self.memory_bytes > MAX_MEMORY_BYTES:
            raise ValueError(f"scrypt memory cost exceeds {MAX_MEMORY_BYTES} bytes")

    @property
    def memory_bytes(self) -> int:
        """Theoretical scrypt memory cost (the standard ``128·r·N`` bound)."""
        return 128 * self.r * self.n

    def encode(self) -> str:
        """The ``pw_alg`` column value."""
        return f"{ALGORITHM}$N={self.n},r={self.r},p={self.p},dklen={self.dklen}"

    @classmethod
    def parse(cls, alg: str) -> ScryptParams:
        """Read a ``pw_alg`` column back. Unknown grammar or an out-of-ceiling
        parameter is :class:`PasswordDataError`, never a silent default:
        verifying against parameters we guessed would be worse than failing."""
        match = _ALG_RE.match(alg) if isinstance(alg, str) else None
        if match is None:
            raise PasswordDataError("stored pw_alg is not a recognised scrypt profile")
        n, r, p, dklen = (int(group) for group in match.groups())
        try:
            return cls(n=n, r=r, p=p, dklen=dklen)
        except ValueError as exc:
            raise PasswordDataError(f"stored pw_alg is unusable: {exc}") from exc


DEFAULT_PARAMS: Final = ScryptParams()


@dataclass(frozen=True)
class PasswordRecord:
    """The ``(pw_hash, pw_alg)`` pair as one value — what a repo writes and
    what :func:`check_password` reads."""

    pw_hash: str
    pw_alg: str

    def __post_init__(self) -> None:
        # STRICT + NOT NULL make this unreachable through a healthy row; it
        # exists so a None from a hand-rolled SELECT fails at construction
        # instead of at the first character of a regex.
        for field, value in (("pw_hash", self.pw_hash), ("pw_alg", self.pw_alg)):
            if not isinstance(value, str) or not value:
                raise PasswordDataError(f"stored {field} is missing or empty")

    @property
    def params(self) -> ScryptParams:
        """The parameters this record declares (raises
        :class:`PasswordDataError` if it declares none we accept)."""
        return ScryptParams.parse(self.pw_alg)

    def encode(self) -> tuple[str, str]:
        """``(pw_hash, pw_alg)`` in column order, for repo INSERTs."""
        return self.pw_hash, self.pw_alg


@dataclass(frozen=True)
class PasswordCheck:
    """Outcome of verifying a candidate against a stored record.

    ``needs_rehash`` describes the **row**, not this verification: it is True
    whenever the record's parameters are not today's policy, including when
    ``ok`` is False. Callers re-hash only on ``ok and needs_rehash`` — the
    flag is information about the stored format, and pretending otherwise
    would tie "is this row healthy" to "did someone guess the password".
    """

    ok: bool
    needs_rehash: bool


def hash_password(
    password: str,
    *,
    params: ScryptParams = DEFAULT_PARAMS,
    salt: bytes | None = None,
) -> PasswordRecord:
    """Derive a storable record for ``password`` under ``params``.

    Production callers pass neither keyword: ``params`` defaults to today's
    policy (and the record records it), ``salt`` defaults to fresh
    :func:`secrets.token_bytes` per password. Both exist for tests and for
    importing material from another system. ``salt`` is not a way to reuse a
    salt — it must still be at least :data:`MIN_SALT_BYTES` long, so a caller
    that "optimizes" by passing a constant gets an error, not a weaker store.
    """
    raw = _password_bytes(password)
    if raw is None:
        raise PasswordInputError(_rejection_reason(password))
    if salt is None:
        salt_bytes = secrets.token_bytes(SALT_BYTES)
    else:
        if len(salt) < MIN_SALT_BYTES:
            raise ValueError(f"salt must be at least {MIN_SALT_BYTES} bytes")
        salt_bytes = bytes(salt)
    digest = _derive(raw, params, salt_bytes)
    return PasswordRecord(
        pw_hash=f"{salt_bytes.hex()}${digest.hex()}",
        pw_alg=params.encode(),
    )


def verify_password(password: str, record: PasswordRecord) -> bool:
    """Does ``password`` match ``record``? (raises
    :class:`PasswordDataError` when the *record* is unusable)."""
    return check_password(password, record).ok


def check_password(password: str, record: PasswordRecord) -> PasswordCheck:
    """Verify and report the row's parameter health in one parse."""
    params, salt, digest = _unpack(record)
    raw = _password_bytes(password)
    # A rejected input never reaches the comparison: `compare_digest` against
    # a digest we did not compute would be honest but pointless.
    ok = raw is not None and hmac.compare_digest(_derive(raw, params, salt), digest)
    return PasswordCheck(ok=ok, needs_rehash=params != DEFAULT_PARAMS)


def needs_rehash(record: PasswordRecord) -> bool:
    """Is this record's parameter profile older than current policy?

    The upgrade write itself is T3.2's job (it happens inside the login
    transaction, next to the ``last_login_at`` bump and the audit row); this
    is just the predicate, kept separate so an ops CLI can sweep the table
    without anyone authenticating.
    """
    return record.params != DEFAULT_PARAMS


def verify_missing_user(password: str) -> bool:
    """Spend the work of a real verification, then report failure.

    Login on an *unknown account* must not return immediately, or response
    timing becomes an account-enumeration oracle over an open-registration
    surface (§8.11). The candidate password is hashed under
    :data:`DEFAULT_PARAMS` with a fresh random salt — same cost shape as
    :func:`verify_password` against a real row, and nothing about the result
    depends on it. Inputs the write side could never have accepted (empty,
    over-length) fall back to an internal constant so that even those stay on
    the "we did the work" branch rather than the fast one. Always returns
    ``False``. Call it on every unknown-account login path (T3.2).
    """
    raw = _password_bytes(password) or _MISSING_USER_PASSWORD
    _derive(raw, DEFAULT_PARAMS, secrets.token_bytes(SALT_BYTES))
    return False


# --- internals ---------------------------------------------------------------

#: Fed to the KDF when a login attempt arrives with input the write side
#: could never have stored, so the unknown-account branch always costs work.
#: Not a secret and not a credential — it can never match anything.
_MISSING_USER_PASSWORD: Final = b"vanilla-agent:anti-enumeration:work-unit"


def _password_bytes(password: str) -> bytes | None:
    """UTF-8 bytes for scrypt, or ``None`` if the input is unusable.

    ``None`` means "no KDF work for this": the write side refuses the same
    three cases, so no hash can exist that one of them would match.
    """
    if not password or len(password) > MAX_PASSWORD_CHARS:
        return None
    try:
        return password.encode("utf-8")
    except UnicodeEncodeError:  # lone surrogate in a JSON body
        return None


def _rejection_reason(password: str) -> str:
    if not password:
        return "password must not be empty"
    if len(password) > MAX_PASSWORD_CHARS:
        return f"password must be at most {MAX_PASSWORD_CHARS} characters"
    return "password must be encodable as UTF-8"


def _derive(raw: bytes, params: ScryptParams, salt: bytes) -> bytes:
    """The one place ``hashlib.scrypt`` is called.

    ``raw`` is already encoded so the input-bound rules cannot drift between
    the verify and the missing-user path.
    """
    try:
        return hashlib.scrypt(
            raw,
            salt=salt,
            n=params.n,
            r=params.r,
            p=params.p,
            dklen=params.dklen,
            maxmem=params.memory_bytes * 2 + MAXMEM_HEADROOM,
        )
    except (ValueError, OverflowError, MemoryError) as exc:
        # hashlib raises ValueError for a rejected cost/length combination;
        # the params are validated and the salt/length bounds are enforced by
        # callers, so anything landing here is a platform/config problem.
        raise PasswordDataError(f"scrypt rejected its parameters: {exc}") from exc


def _unpack(record: PasswordRecord) -> tuple[ScryptParams, bytes, bytes]:
    """Parse a record into ``(params, salt, expected_digest)``.

    Length of the digest must equal the declared ``dklen``: a truncated column
    would otherwise verify as a permanent mismatch, which reads to the user as
    "your password is wrong" forever.
    """
    params = record.params
    match = _HASH_RE.match(record.pw_hash)
    if match is None:
        raise PasswordDataError("stored pw_hash is malformed")
    try:
        salt = bytes.fromhex(match.group(1))
        digest = bytes.fromhex(match.group(2))
    except ValueError as exc:  # odd length: the character class allows it
        raise PasswordDataError("stored pw_hash is not valid hex") from exc
    if len(salt) < MIN_SALT_BYTES:
        raise PasswordDataError("stored salt is shorter than the accepted minimum")
    if len(digest) != params.dklen:
        raise PasswordDataError("stored digest length disagrees with pw_alg dklen")
    return params, salt, digest
