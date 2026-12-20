"""The hermetic boot environment: names from `.env.example`, values by rule (r3.107).

Why derived rather than listed: ``config/*.yaml`` reaches its credentials
through ``${env:NAME}`` (§8.6, ADR-007), so *every* test that boots the shipped
config needs exactly those names present. A dict repeated per suite is a second
author of that list, and the second author is always the one that is stale: an
enabled MCP server added one ``${env:ALI_KEY}`` and ~25 app-boot tests refused
to assemble until the mapping was patched in three places. The template owns
the NAME set; this module owns the VALUE rule. One author each.

Value rules, in order:

1. **credential-shaped name** (last ``_``-separated component in
   :data:`CREDENTIAL_SUFFIXES`) → :data:`FAKE_SECRET`, always. A test must never
   hold a live key, whoever edited the template last, and name-based coverage is
   the part that cannot drift silently.
2. **empty value** → :data:`FAKE_BLANK`, because an empty ``${env:}`` expansion
   is a loader *refusal*, not "unset": a template typo would otherwise surface
   as an unrelated config error in whichever test booted first.
3. otherwise the value is kept verbatim — non-secret template entries are
   defaults worth exercising. Rule 3 is only safe because
   ``test_repo_hygiene.test_env_template_values_are_placeholders`` pins that
   every uncommented value in the template is ``<placeholder>`` or empty.

Not here: the service's own env surface (`app/core/env.py`'s whitelist, pinned
by ``test_env.py``) and cases that deliberately hand the loader a *narrow*
environment (``test_config_trust.py``) or a minimal subprocess one
(``test_ops_scripts.py``) — those are making the opposite point and must keep
their literals.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from app.core.env import read_dotenv

__all__ = [
    "CREDENTIAL_SUFFIXES",
    "ENV_TEMPLATE",
    "FAKE_BLANK",
    "FAKE_SECRET",
    "credential_name",
    "hermetic_environ",
]

REPO_ROOT = Path(__file__).resolve().parents[3]

#: The deployment template is the single source of the NAME set.
ENV_TEMPLATE: Final = REPO_ROOT / ".env.example"

#: The value a credential-shaped name always gets, in every hermetic boot.
FAKE_SECRET: Final = "test-key-not-a-secret"

#: The value an empty template entry gets (empty is a refusal, not an absence).
FAKE_BLANK: Final = "test-value-not-a-secret"

#: Last name component ⇒ a secret. Deliberately a *name* rule, not a value
#: heuristic: the shape of a live key is whatever the vendor decides, while the
#: name is what the operator (and the reviewer of the diff) sees.
CREDENTIAL_SUFFIXES: Final = frozenset(
    {
        "KEY",
        "SECRET",
        "SECRETS",
        "TOKEN",
        "PASSWORD",
        "PASSWD",
        "PASSPHRASE",
        "CREDENTIAL",
        "CREDENTIALS",
        "AUTH",
        "CERT",
    }
)


def credential_name(name: str) -> bool:
    """Is this variable name shaped like a credential?

    Two spells, because vendors differ: the last ``_``-separated component
    (``ALI_KEY``, ``GH_TOKEN``) and a bare suffix with no separator
    (``PGPASSWORD``). Erring toward calling a name a credential is the safe
    direction — the cost is a test that gets a fake value where it could have
    had the template's, and the template's non-secret values are placeholders
    anyway (see the hygiene guard).
    """
    upper = name.upper()
    if upper.rpartition("_")[2] in CREDENTIAL_SUFFIXES:
        return True
    return any(upper.endswith(suffix) for suffix in CREDENTIAL_SUFFIXES)


def hermetic_value(name: str, template_value: str) -> str:
    """Apply the value rules to one template entry."""
    if credential_name(name):
        return FAKE_SECRET
    if not template_value.strip():
        return FAKE_BLANK
    return template_value


def hermetic_environ() -> dict[str, str]:
    """``${env:}``-ready mapping: names the template sets, values by rule."""
    return {
        name: hermetic_value(name, value)
        for name, value in read_dotenv(ENV_TEMPLATE).items()
    }
