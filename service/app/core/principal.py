"""The authenticated actor (§8.2) — the DB layer's identity primitive.

ADR-004: there is **no role** on a principal. The only privilege split is
"HTTP surface: any registered user, own data only" vs "shell surface:
ops" — so identity here is exactly one user id, nothing more.

Why this lives in core, not under the repos: M3 (T3.x session
resolution) *produces* Principals from the sessions table, and every M2
repository *consumes* one as a mandatory argument. That argument shape
is the §8.2 防呆 ("必须传 principal"): a repo method physically cannot
query another user's rows because there is no user_id parameter to pass —
the predicate comes from the principal, never from the caller's query.

T2.4 keeps it deliberately minimal (one field). When M3 adds session
metadata next to the identity (ttl/sliding-touch bookkeeping), that
state belongs to the auth layer, not here: consumers of repos should
keep working with just `.user_id`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class Principal:
    """`user_id` as a canonical lowercase string (UUIDs are accepted and
    normalized, matching what the TEXT-PK schema stores)."""

    user_id: str

    def __post_init__(self) -> None:
        if isinstance(self.user_id, uuid.UUID):  # defensive: str() of a UUID
            object.__setattr__(self, "user_id", str(self.user_id))
        if not isinstance(self.user_id, str) or not self.user_id.strip():
            raise ValueError("Principal requires a non-empty user_id")
