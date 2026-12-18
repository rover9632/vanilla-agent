"""Unit tests for ``app.tools.builtin.net`` (docs/plan.md T6.7).

The plan's acceptance line is four refusals and one fetch — *"私有地址/元数据
IP/非 http scheme/allowlist 外域名被拒；本地 fixture 正常抓取"* — and those are
groups B, C and A/D below. Everything else here guards the properties the
acceptance line implies but cannot itself enumerate: the *order* of the guards
(a refusal must happen before any name is resolved or any byte is requested,
so a denied host never learns it was probed), per-hop re-validation (a 302 is
model-visible input, not a free pass), the budget arithmetic on both caps, and
the shape of the one spec M7 and the registry will consume.

Two seams replace the network, and the split is deliberate:

* :func:`set_resolver` replaces ``net._resolve`` (the ``loop.getaddrinfo``
  wrapper) — the address guard is about *which answers are trusted*, and real
  DNS cannot be asked for hostile answers on demand;
* :func:`use_transport` installs an ``httpx.MockTransport`` through
  ``net._TEST_TRANSPORT`` — everything above transport (allowlist, redirect
  loop, content-type gate, caps) runs for real, in-process. Since T15.1 the
  seam sees the PINNED request: URL host is the validated address, the
  compared name lives in the ``host`` header and the ``sni_hostname``
  extension — which is the point, what a test watches is what a socket dials.

Because both are module attributes, each test names what the code must *not*
have done by asserting on the recorded requests, not by trusting absence.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from tool_helpers import make_snapshot, sandbox_context, tools_config

from app.config.schema import BUILTIN_TOOL_NAMES
from app.config.snapshot import ConfigSnapshot
from app.tools.base import ToolContext, ToolKind, ToolResult, ToolSpec
from app.tools.builtin import BUILTIN_TOOL_SPECS
from app.tools.builtin import net as net_module
from app.tools.builtin.net import NET_TOOL_SPECS, html_to_text, match_domain
from app.tools.registry import ToolRegistry
from app.workspace.paths import WorkspacePaths

USER = "019b76da-a800-7769-a83c-2065d5230043"
SPECS: dict[str, ToolSpec] = {spec.name: spec for spec in NET_TOOL_SPECS}

#: A routable address standing in for "the allowlisted site's own DNS".
PUBLIC = "93.184.216.34"
#: A second routable answer, for the multi-address pinning cases (this one is
#: example.com's real v6 address — pinning must speak IPv6 literals too).
OTHER_PUBLIC = "2606:2800:220:1d7:214:1824:2a00:929"

ALLOWED_URL = "https://docs.example.com/page"


# ---------------------------------------------------------------------------
# harness
# ---------------------------------------------------------------------------


@pytest.fixture
def ws(tmp_path: Path) -> WorkspacePaths:
    data = tmp_path / "data"
    data.mkdir()
    return WorkspacePaths.for_user(data, USER)


def net_snapshot(
    allowed: tuple[str, ...] = ("docs.example.com",), **knobs: Any
) -> ConfigSnapshot:
    entry: dict[str, object] = {"enabled": True, "allowed_domains": list(allowed)}
    entry.update(knobs)
    return make_snapshot(tools=tools_config({"tools": {"http_fetch": entry}}))


def context(ws: WorkspacePaths, snapshot: ConfigSnapshot, **kw: Any) -> ToolContext:
    return sandbox_context(ws, None, snapshot=snapshot, **kw)


def set_resolver(monkeypatch: pytest.MonkeyPatch, *answers: str) -> list[str]:
    """Pin what the host's name resolution will claim, and record who asked."""
    asked: list[str] = []

    async def fake(host: str, port: int) -> list[str]:
        asked.append(host)
        return list(answers)

    monkeypatch.setattr(net_module, "_resolve", fake)
    return asked


def explode_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any resolution attempt is a test failure (the refusal must precede it)."""

    async def fake(host: str, port: int) -> list[str]:
        raise AssertionError(f"refused URL must not resolve {host!r}")

    monkeypatch.setattr(net_module, "_resolve", fake)


def use_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def probe(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(net_module, "_TEST_TRANSPORT", httpx.MockTransport(probe))
    return seen


def ok(body: bytes = b"hello", **headers: str) -> httpx.Response:
    return httpx.Response(
        200, content=body, headers={"content-type": "text/plain", **headers}
    )


async def fetch(ctx: ToolContext, url: str) -> ToolResult:
    result = await net_module.http_fetch(ctx, {"url": url})
    assert isinstance(result.content, str)
    return result


# ---------------------------------------------------------------------------
# A. allowlist semantics (rule 3)
# ---------------------------------------------------------------------------


class TestAllowlist:
    """The roster's two postures, ADR-017 (T15.2): ``unlisted: deny`` is the
    pre-M15 structural refusal (these cases pass the knob explicitly — it is no
    longer the default), ``unlisted: ask`` makes the handler NOT refuse and the
    approval card (engine side, ``TestFetchScope`` in test_permissions_engine)
    the gate. What both postures share — denied_domains outranking everything,
    the address guard, the per-hop rule — is asserted below without a knob.
    """

    async def test_empty_allowlist_denies_before_anything_happens(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        explode_resolver(monkeypatch)
        seen = use_transport(monkeypatch, lambda r: ok())
        result = await fetch(
            context(ws, net_snapshot(allowed=(), unlisted="deny")), ALLOWED_URL
        )
        assert not result.ok
        assert "empty allowlist" in result.content
        assert "unlisted: deny" in result.content
        assert "config/tools.yaml" in result.content
        assert seen == []

    async def test_empty_allowlist_with_ask_is_not_a_configured_off(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Ask mode's empty roster: no short-circuit, the handler proceeds and
        the gate is the card the engine raised before this run reached here."""
        set_resolver(monkeypatch, PUBLIC)
        seen = use_transport(monkeypatch, lambda r: ok())
        result = await fetch(context(ws, net_snapshot(allowed=())), ALLOWED_URL)
        assert result.ok, result.content
        assert len(seen) == 1

    async def test_host_outside_the_allowlist_is_named_and_not_requested(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        explode_resolver(monkeypatch)
        seen = use_transport(monkeypatch, lambda r: ok())
        result = await fetch(
            context(ws, net_snapshot(unlisted="deny")), "https://evil.example.org/x"
        )
        assert not result.ok
        assert "evil.example.org" in result.content
        assert "not on this run's http_fetch allowlist" in result.content
        assert seen == []

    async def test_unlisted_host_in_ask_mode_reaches_the_gate_above_the_handler(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The handler's answer for an unlisted host under ask is "proceed":
        refusing here would be the deny posture wearing the ask knob's name.
        (That proceeding is safe is the card's claim, proved engine-side.)"""
        set_resolver(monkeypatch, PUBLIC)
        seen = use_transport(monkeypatch, lambda r: ok())
        result = await fetch(context(ws, net_snapshot()), "https://other.example.org/x")
        assert result.ok, result.content
        assert len(seen) == 1

    async def test_denied_domains_outrank_the_allowlist(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The hard list beats the exempt list — and the refusal is structural
        (before any resolution), so a card approval could never have lifted it."""
        explode_resolver(monkeypatch)
        seen = use_transport(monkeypatch, lambda r: ok())
        snap = net_snapshot(denied_domains=["docs.example.com"])
        result = await fetch(context(ws, snap), ALLOWED_URL)
        assert not result.ok and "deny list" in result.content
        assert seen == []

    async def test_exact_entry_does_not_imply_subdomains(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(monkeypatch, lambda r: ok())
        deny = net_snapshot(unlisted="deny")
        assert (await fetch(context(ws, deny), ALLOWED_URL)).ok
        sub = await fetch(context(ws, deny), "https://cdn.docs.example.com/x")
        assert not sub.ok and "not on this run" in sub.content

    async def test_wildcard_covers_apex_and_every_subdomain(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(monkeypatch, lambda r: ok())
        ctx = context(ws, net_snapshot(allowed=("*.docs.example.com",)))
        for url in (
            "https://docs.example.com/x",  # the apex, by the chosen semantics
            "https://api.docs.example.com/x",
            "https://a.b.c.docs.example.com/x",
        ):
            assert (await fetch(ctx, url)).ok, url

    async def test_wildcard_does_not_swallow_a_lookalike_suffix(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Table-driven: the boundary cases do not need a context at all.
        patterns = ("*.docs.example.com",)
        assert match_domain("docs.example.com", patterns)
        assert match_domain("x.docs.example.com", patterns)
        assert not match_domain("evil-docs.example.com", patterns)
        assert not match_domain("docs.example.com.evil.net", patterns)
        assert not match_domain("example.com", patterns)
        assert match_domain("api.example.com", ("api.example.com",))
        assert not match_domain("example.com", ("api.example.com",))

    async def test_case_trailing_dot_and_port_are_the_same_host(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        seen = use_transport(monkeypatch, lambda r: ok())
        result = await fetch(
            context(ws, net_snapshot()), "HTTP://DOCS.Example.COM.:8443/page"
        )
        assert result.ok, result.content
        # T15.1: the URL host is the PINNED address — the compared name survives
        # where the peer reads it: the authority header and the SNI extension.
        assert str(seen[0].url.host) == PUBLIC
        assert seen[0].url.port == 8443
        assert seen[0].headers["host"] == "docs.example.com:8443"
        assert seen[0].extensions["sni_hostname"] == "docs.example.com"

    async def test_unicode_host_compares_in_idna(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(monkeypatch, lambda r: ok())
        ctx = context(ws, net_snapshot(allowed=("xn--bcher-kva.example",)))
        assert (await fetch(ctx, "https://bücher.example/dos")).ok

    async def test_underscore_hostnames_are_refused_not_resolved(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        explode_resolver(monkeypatch)
        use_transport(monkeypatch, lambda r: ok())
        result = await fetch(context(ws, net_snapshot()), "https://x_y.example.com/")
        assert not result.ok
        assert "well-formed hostname" in result.content

    async def test_ip_literal_needs_its_own_entry(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A ``*.`` pattern can never light up an IP: wildcards speak hostnames.
        explode_resolver(monkeypatch)
        use_transport(monkeypatch, lambda r: ok())
        result = await fetch(
            context(ws, net_snapshot(unlisted="deny")), f"http://{PUBLIC}/x"
        )
        assert not result.ok and "not on this run" in result.content

    async def test_allowlisted_public_ip_is_fetched(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        explode_resolver(monkeypatch)  # literals never go through DNS
        use_transport(monkeypatch, lambda r: ok())
        ctx = context(ws, net_snapshot(allowed=(PUBLIC,)))
        assert (await fetch(ctx, f"http://{PUBLIC}/x")).ok


# ---------------------------------------------------------------------------
# B. the address guard (rule 4) — the plan's 私有地址/元数据 IP cases
# ---------------------------------------------------------------------------


class TestSsrf:
    @pytest.mark.parametrize(
        ("address", "needle"),
        [
            ("127.0.0.1", "loopback"),
            ("10.0.0.5", "private"),
            ("192.168.1.1", "private"),
            ("172.16.9.9", "private"),
            ("169.254.169.254", "link-local"),  # the cloud metadata address
            ("224.0.0.1", "multicast"),
            ("::1", "loopback"),
            ("fc00::1", "private"),  # unique-local
            ("fe80::1", "link-local"),
            ("240.0.0.1", "reserved"),
            ("::ffff:127.0.0.1", "loopback"),  # v4-mapped must not sneak through
            ("0.0.0.0", "unspecified"),
        ],
    )
    async def test_allowlisted_name_pointing_at_an_internal_address_is_refused(
        self,
        ws,
        monkeypatch: pytest.MonkeyPatch,
        address: str,
        needle: str,
    ) -> None:
        set_resolver(monkeypatch, address)
        seen = use_transport(monkeypatch, lambda r: ok())
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert not result.ok, address
        assert address in result.content
        assert needle in result.as_text().lower()
        assert "SSRF" in result.content or "allowlisted" in result.content
        assert seen == []

    async def test_one_bad_address_among_good_ones_is_fatal(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC, "10.1.2.3")
        use_transport(monkeypatch, lambda r: ok())
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert not result.ok and "10.1.2.3" in result.content

    async def test_private_ip_literal_entry_still_refuses(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The duality the docs promise: an allowlist entry is a *site* choice,
        # never a licence to reach internal space.
        explode_resolver(monkeypatch)
        use_transport(monkeypatch, lambda r: ok())
        ctx = context(ws, net_snapshot(allowed=("127.0.0.1",)))
        result = await fetch(ctx, "http://127.0.0.1:8080/admin")
        assert not result.ok and "loopback" in result.content

    async def test_dns_failure_is_readable(
        self, monkeypatch: pytest.MonkeyPatch, ws
    ) -> None:
        async def boom(host: str, port: int) -> list[str]:
            raise OSError(-2, "Name or service not known")

        monkeypatch.setattr(net_module, "_resolve", boom)
        use_transport(monkeypatch, lambda r: ok())
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert not result.ok
        assert "could not be resolved" in result.content
        assert "Traceback" not in result.content

    async def test_empty_dns_answer_is_readable(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch)
        use_transport(monkeypatch, lambda r: ok())
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert not result.ok and "no address" in result.content


# ---------------------------------------------------------------------------
# B2. the pinned connection (T15.1) — validated address == dialed address
# ---------------------------------------------------------------------------


class TestPinning:
    async def test_the_wire_dials_the_validated_address(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The rebinding case, stated as a construction claim.

        The guard's address list IS the dial list: after the checks pass, the
        name is never looked up again — the transport sees the IP, so a DNS
        record that flips between check and connect has no second answer to
        disagree with. One resolution per hop, the validated literal on the
        wire, the compared name in the two places the peer reads it.
        """
        asked = set_resolver(monkeypatch, PUBLIC)
        seen = use_transport(monkeypatch, lambda r: ok())
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert result.ok, result.content
        assert asked == ["docs.example.com"], "pinning must not resolve a second time"
        assert str(seen[0].url.host) == PUBLIC
        assert seen[0].headers["host"] == "docs.example.com"
        assert seen[0].extensions["sni_hostname"] == "docs.example.com"

    async def test_every_validated_address_gets_its_connection_attempt(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Connection-phase failure walks the answers, not new names.

        Before pinning, anyio's own resolve-and-loop tried every address of the
        name; pinning must not turn a dual-stack host into "first answer or
        nothing". The path survives verbatim across the retry — only the dialed
        address moves.
        """
        set_resolver(monkeypatch, OTHER_PUBLIC, PUBLIC)

        def flaky(request: httpx.Request) -> httpx.Response:
            if request.url.host == OTHER_PUBLIC:
                raise httpx.ConnectError("no route to host")
            return ok()

        seen = use_transport(monkeypatch, flaky)
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert result.ok, result.content
        assert [str(r.url.host) for r in seen] == [OTHER_PUBLIC, PUBLIC]
        assert all(str(r.url.path) == "/page" for r in seen)

    async def test_all_addresses_refusing_is_one_connect_message(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Exhausting the answer list lands on the existing transport sentence —
        pinning adds a walk, not a new failure class."""
        set_resolver(monkeypatch, OTHER_PUBLIC, PUBLIC)

        def dead(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        seen = use_transport(monkeypatch, dead)
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert not result.ok
        assert [str(r.url.host) for r in seen] == [OTHER_PUBLIC, PUBLIC]
        assert "the connection to docs.example.com failed" in result.content

    async def test_a_post_connect_failure_is_not_retried(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The retry window closes the moment a socket is established.

        A read timeout means the first server already received the request;
        re-sending it to the next address would make the tool double-send what
        the model asked for once — the same discipline that keeps redirects
        manual. Only ``ConnectError``/``ConnectTimeout`` walk the list.
        """
        set_resolver(monkeypatch, OTHER_PUBLIC, PUBLIC)

        def slow(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("wedged after connect")

        seen = use_transport(monkeypatch, slow)
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert not result.ok
        assert len(seen) == 1, "a connected attempt must not be repeated"
        assert "timed out" in result.content

    async def test_ipv6_answers_are_pinned_as_literals(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An AAAA-only site still dials its validated address, not a name.

        ``httpx`` renders the origin as a bracketed literal; the compared name
        rides in the header/extension exactly as on v4 — the pin is not an
        IPv4-shaped trick that IPv6 requests quietly skip.
        """
        set_resolver(monkeypatch, OTHER_PUBLIC)
        seen = use_transport(monkeypatch, lambda r: ok())
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert result.ok, result.content
        assert str(seen[0].url) == f"https://[{OTHER_PUBLIC}]/page"
        assert seen[0].headers["host"] == "docs.example.com"
        assert seen[0].extensions["sni_hostname"] == "docs.example.com"

    async def test_a_literal_ip_url_pins_to_itself(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """For an address-shaped URL, pinning is the identity map: no DNS ever
        runs (``explode_resolver``), and the name slots carry the literal —
        which is precisely what the unpinned path already put on the wire."""
        explode_resolver(monkeypatch)
        seen = use_transport(monkeypatch, lambda r: ok())
        ctx = context(ws, net_snapshot(allowed=(PUBLIC,)))
        assert (await fetch(ctx, f"http://{PUBLIC}/x")).ok
        assert str(seen[0].url.host) == PUBLIC
        assert seen[0].headers["host"] == PUBLIC
        assert seen[0].extensions["sni_hostname"] == PUBLIC

    async def test_each_redirect_hop_reauthorizes_and_repins(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A 302 is model-visible input: every hop runs the guard set on its
        own and gets its own pin, and a RELATIVE Location still resolves
        against the site's NAME — if the join ran on the pinned URL, the
        follow-up would carry the literal as its own authority and a
        name-based virtual host would answer the wrong site."""
        asked = set_resolver(monkeypatch, PUBLIC)

        def hopper(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/page":
                return httpx.Response(302, headers={"location": "/final"})
            assert request.headers["host"] == "docs.example.com"
            return ok(b"arrived")

        seen = use_transport(monkeypatch, hopper)
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert result.ok, result.content
        assert asked == ["docs.example.com", "docs.example.com"], (
            "the hop re-resolves — and pins whatever the fresh answer cleared"
        )
        assert [str(r.url.host) for r in seen] == [PUBLIC, PUBLIC]
        assert [r.url.path for r in seen] == ["/page", "/final"]


# ---------------------------------------------------------------------------
# C. URL shape (rule 2) — the plan's 非 http scheme case
# ---------------------------------------------------------------------------


class TestUrlShape:
    @pytest.mark.parametrize(
        "url",
        [
            "ftp://docs.example.com/file",
            "file:///etc/passwd",
            "gopher://docs.example.com/",
            "data:text/html,<script>",
            "javascript:alert(1)",
            "docs.example.com/page",  # no scheme at all
            "http:///x",  # no host at all
            "http://:8080/x",
        ],
    )
    async def test_only_http_and_https_get_through(
        self, ws, monkeypatch: pytest.MonkeyPatch, url: str
    ) -> None:
        explode_resolver(monkeypatch)
        seen = use_transport(monkeypatch, lambda r: ok())
        result = await fetch(context(ws, net_snapshot(allowed=("*.example.com",))), url)
        assert not result.ok
        assert "http(s)" in result.content
        assert seen == []

    async def test_a_port_that_is_not_a_number_never_reaches_the_client(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # httpx.URL itself raises here — the parse guard, not the scheme guard,
        # owns this message (and InvalidURL is *not* a ValueError).
        explode_resolver(monkeypatch)
        seen = use_transport(monkeypatch, lambda r: ok())
        result = await fetch(
            context(ws, net_snapshot()), "http://docs.example.com:abc/x"
        )
        assert not result.ok and "not a URL this tool can use" in result.as_text()
        assert seen == []

    async def test_credentials_in_the_url_are_refused_not_forwarded(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        explode_resolver(monkeypatch)
        use_transport(monkeypatch, lambda r: ok())
        result = await fetch(
            context(ws, net_snapshot()), "https://user:pw@docs.example.com/x"
        )
        assert not result.ok and "credentials" in result.content

    async def test_garbage_url_is_refused(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        explode_resolver(monkeypatch)
        use_transport(monkeypatch, lambda r: ok())
        result = await fetch(context(ws, net_snapshot()), "http://exa mple.com/ x")
        assert not result.ok and "not a" in result.content


# ---------------------------------------------------------------------------
# D. redirects (rule 5) — every hop re-runs the guards
# ---------------------------------------------------------------------------


class TestRedirects:
    async def test_same_host_redirect_is_followed_and_reported(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked = set_resolver(monkeypatch, PUBLIC)

        def route(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/old":
                return httpx.Response(302, headers={"location": "/new"})
            return ok(b"arrived")

        seen = use_transport(monkeypatch, route)
        result = await fetch(
            context(ws, net_snapshot()), "https://docs.example.com/old"
        )
        assert result.ok, result.content
        assert "arrived" in result.content
        assert "after 1 redirect" in result.content
        assert result.metadata["redirects"] == 1
        assert [r.url.path for r in seen] == ["/old", "/new"]
        # Rule 5 means rule 4 again: the second hop re-resolves rather than
        # trusting the first hop's answer.
        assert asked == ["docs.example.com", "docs.example.com"]

    async def test_relative_location_resolves_against_the_current_hop(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)

        def route(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/a/b/c":
                return httpx.Response(301, headers={"location": "../d"})
            assert request.url.path == "/a/d"
            return ok()

        use_transport(monkeypatch, route)
        assert (
            await fetch(context(ws, net_snapshot()), "https://docs.example.com/a/b/c")
        ).ok

    async def test_redirect_onto_an_unlisted_host_is_refused_at_the_hop(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)

        def route(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                302, headers={"location": "https://evil.example.net/x"}
            )

        seen = use_transport(monkeypatch, route)
        result = await fetch(context(ws, net_snapshot(unlisted="deny")), ALLOWED_URL)
        assert not result.ok and "evil.example.net" in result.content
        assert len(seen) == 1  # the second site was never contacted

    async def test_redirect_onto_a_denied_host_is_refused_at_the_hop(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Per-hop denied_domains under ask mode.

        The engine gated the FIRST hop only; the redirect's destination never
        saw a card, so approving hop 1 must not read as approving hop 2 — the
        handler's own list is the hop boundary's gate.
        """
        set_resolver(monkeypatch, PUBLIC)

        def route(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                302, headers={"location": "https://blocked.example.net/x"}
            )

        seen = use_transport(monkeypatch, route)
        snap = net_snapshot(denied_domains=["*.example.net"])
        result = await fetch(context(ws, snap), ALLOWED_URL)
        assert not result.ok and "deny list" in result.content
        assert len(seen) == 1  # the denied hop was never contacted

    async def test_redirect_into_internal_space_is_refused(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)

        def route(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                302, headers={"location": "http://169.254.169.254/latest/meta"}
            )

        seen = use_transport(monkeypatch, route)
        ctx = context(ws, net_snapshot(allowed=("docs.example.com", "169.254.169.254")))
        result = await fetch(ctx, ALLOWED_URL)
        assert not result.ok and "link-local" in result.content
        assert len(seen) == 1

    async def test_redirect_chain_beyond_the_bound_abandons(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)

        def route(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": f"/h{request.url.path}"})

        seen = use_transport(monkeypatch, route)
        ctx = context(ws, net_snapshot(max_redirects=2))
        result = await fetch(ctx, "https://docs.example.com/a")
        assert (
            not result.ok and "redirected more than the configured 2" in result.content
        )
        assert len(seen) == 3  # original + 2 followed, then stop

    async def test_zero_bound_refuses_the_first_redirect(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(
            monkeypatch,
            lambda r: httpx.Response(302, headers={"location": "/x"}),
        )
        ctx = context(ws, net_snapshot(max_redirects=0))
        result = await fetch(ctx, ALLOWED_URL)
        assert not result.ok and "redirected more than" in result.content

    async def test_redirect_without_location_is_said_so(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(monkeypatch, lambda r: httpx.Response(302))
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert not result.ok and "no Location" in result.content

    async def test_scheme_change_on_redirect_is_refused(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(
            monkeypatch,
            lambda r: httpx.Response(
                302, headers={"location": "ftp://docs.example.com/x"}
            ),
        )
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert not result.ok and "http(s)" in result.content


# ---------------------------------------------------------------------------
# E. response handling — the plan's 本地 fixture 正常抓取 plus the type gate
# ---------------------------------------------------------------------------


class TestResponse:
    async def test_plain_text_round_trip(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(monkeypatch, lambda r: ok(b"the answer is 42"))
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert result.ok
        assert "the answer is 42" in result.content
        assert result.as_text().startswith("[200 text/plain · docs.example.com")
        assert result.metadata["status_code"] == 200
        assert result.metadata["truncated"] is False

    async def test_get_only_and_identifying_headers(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        seen = use_transport(monkeypatch, lambda r: ok())
        await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert seen[0].method == "GET"
        assert seen[0].headers["user-agent"] == net_module.USER_AGENT
        assert "cookie" not in seen[0].headers

    async def test_html_is_reduced_to_text(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        page = (
            b"<html><head><title>T</title><style>b{color}</style></head>"
            b"<body><h1>Alpha</h1><p>caf&eacute; &amp; cr&egrave;me</p>"
            b"<script>evil()</script><p>next\xc2\xa0line</p></body></html>"
        )

        def route(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, content=page, headers={"content-type": "text/html; charset=utf-8"}
            )

        use_transport(monkeypatch, route)
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert result.ok
        body = result.as_text()
        assert "Alpha" in body and "café & crème" in body
        assert (
            "evil()" not in body
            and "color" not in body
            and "T" not in body.split("Alpha")[0]
        )
        assert "next line" in body
        assert "html_to_text" not in body  # no Python vocabulary in model text

    async def test_undeclared_content_type_is_treated_as_text(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(monkeypatch, lambda r: httpx.Response(200, content=b"bare bytes"))
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert result.ok
        assert "bare bytes" in result.as_text()
        assert "no content type" in result.as_text()

    async def test_application_json_is_text(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(
            monkeypatch,
            lambda r: httpx.Response(
                200, content=b'{"ok": 1}', headers={"content-type": "application/json"}
            ),
        )
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert result.ok and '{"ok": 1}' in result.as_text()

    async def test_binary_media_is_refused_by_name(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(
            monkeypatch,
            lambda r: httpx.Response(
                200, content=b"\x89PNG", headers={"content-type": "image/png"}
            ),
        )
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert not result.ok and "image/png" in result.content

    async def test_structured_suffixes_count_as_text(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(
            monkeypatch,
            lambda r: httpx.Response(
                200,
                content=b'{"a":1}',
                headers={"content-type": "application/vnd.api+json"},
            ),
        )
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert result.ok and '{"a":1}' in result.content

    async def test_declared_charset_decodes_unknown_one_falls_back(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        routes = {
            "/latin": httpx.Response(
                200,
                content="café".encode("latin-1"),
                headers={"content-type": "text/plain; charset=iso-8859-1"},
            ),
            "/bogus": httpx.Response(
                200,
                content="naïve".encode(),
                headers={
                    "content-type": "text/plain; charset=definitely-not-a-charset"
                },
            ),
        }
        use_transport(monkeypatch, lambda r: routes[r.url.path])
        ctx = context(ws, net_snapshot())
        assert "café" in (await fetch(ctx, "https://docs.example.com/latin")).content
        assert "naïve" in (await fetch(ctx, "https://docs.example.com/bogus")).content

    @pytest.mark.parametrize("status,body", [(404, b"missing"), (500, b"boom")])
    async def test_error_statuses_answer_with_the_status_not_the_page(
        self,
        ws,
        monkeypatch: pytest.MonkeyPatch,
        status: int,
        body: bytes,
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(monkeypatch, lambda r: httpx.Response(status, content=body))
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert not result.ok
        assert str(status) in result.content
        assert body.decode() not in result.content

    async def test_empty_body_is_an_answer(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(monkeypatch, lambda r: ok(b""))
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert result.ok and "no readable text" in result.content


# ---------------------------------------------------------------------------
# F. caps (size/timeout/result budget)
# ---------------------------------------------------------------------------


class TestCaps:
    async def test_body_capped_at_max_response_bytes(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(monkeypatch, lambda r: ok(b"x" * 5000))
        ctx = context(ws, net_snapshot(max_response_bytes=1000))
        result = await fetch(ctx, ALLOWED_URL)
        assert result.ok
        assert result.metadata["truncated"] is True
        assert result.metadata["bytes_read"] == 1000
        assert "max_response_bytes" in result.content
        assert len(result.as_text().encode()) < 5000

    async def test_result_budget_holds_the_head_and_names_the_cut(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)
        use_transport(monkeypatch, lambda r: ok(b"line\n" * 5000))
        ctx = context(ws, net_snapshot(), budget=800)
        result = await fetch(ctx, ALLOWED_URL)
        assert result.ok
        assert result.as_text().startswith("[200 text/plain")  # the head survived
        assert "bytes of text not shown" in result.content
        assert (
            len(result.as_text().encode()) <= 800 + net_module.NOTE_RESERVE_BYTES + 32
        )

    async def test_transport_failures_are_prose_not_tracebacks(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)

        def boom(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("timed out", request=request)

        use_transport(monkeypatch, boom)
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert not result.ok
        assert "timed out" in result.content
        assert "Traceback" not in result.content

    async def test_unexpected_httpx_error_is_named_not_dumped(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)

        def boom(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadError("stream broke mid-response", request=request)

        use_transport(monkeypatch, boom)
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert not result.ok
        assert "http_fetch failed" in result.as_text()
        assert "ReadError" in result.as_text()
        assert "Traceback" not in result.as_text()

    async def test_connect_error_names_the_host(
        self, ws, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        set_resolver(monkeypatch, PUBLIC)

        def boom(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("[Errno 111] Connection refused", request=request)

        use_transport(monkeypatch, boom)
        result = await fetch(context(ws, net_snapshot()), ALLOWED_URL)
        assert (
            not result.ok and "connection to docs.example.com failed" in result.content
        )


# ---------------------------------------------------------------------------
# G. the spec, and how it lands in the surrounding layers
# ---------------------------------------------------------------------------


class TestSpec:
    def test_http_fetch_joins_the_roster(self) -> None:
        assert "http_fetch" in {spec.name for spec in BUILTIN_TOOL_SPECS}
        spec = SPECS["http_fetch"]
        assert spec.kind is ToolKind.NETWORK
        assert spec.read_only is False  # ADR-009 posture: egress asks
        assert spec.destructive is False
        assert spec.concurrency_safe is True
        assert spec.timeout_s == net_module.FETCH_TIMEOUT_CEILING_S
        assert spec.max_result_bytes == net_module.FETCH_RESULT_CEILING_BYTES
        assert spec.implemented

    def test_metadata_table_agrees(self) -> None:
        # T6.8 derives ``/capabilities`` from the specs, so the assertion is that the
        # implemented name is both in the catalog's legal set and in the derived rows.
        from app.api.capabilities import implemented_tools

        assert "http_fetch" in BUILTIN_TOOL_NAMES
        assert "http_fetch" in implemented_tools()

    def test_permission_target_is_the_host(self) -> None:
        spec = SPECS["http_fetch"]
        target = spec.target_for({"url": "HTTPS://API.Example.com./deep/path?q=1"})
        assert target == "api.example.com"
        assert spec.target_for({"url": "not a url"}) is None
        assert spec.target_for({}) is None
        assert spec.target_for({"url": "http://[::1"}) is None  # broken literal
        assert spec.target_for({"url": "https://x_y.example/"}) is None
        assert (
            spec.target_for({"url": "https://b\xfccher.example/x"})
            == "xn--bcher-kva.example"
        )

    def test_registry_consumes_it(self) -> None:
        snapshot = net_snapshot(allowed=("docs.example.com",))
        registry = ToolRegistry.build(snapshot, list(BUILTIN_TOOL_SPECS))
        assert "http_fetch" in registry.names
        assert "http_fetch" not in registry.unimplemented
        entry = registry.get("http_fetch")
        assert entry is not None
        # The ceilings in the spec may only ever clamp what config asks for.
        assert entry.limits.timeout_s <= net_module.FETCH_TIMEOUT_CEILING_S

    def test_description_states_the_contract(self) -> None:
        spec = SPECS["http_fetch"]
        text = spec.description.lower()
        # ADR-017's contract, in the text the model reads: approval is the gate
        # (not a roster), the hard list and the address classes refuse whatever
        # approval said, per-hop re-checks, untrusted everything.
        for needle in (
            "approval",
            "deny-listed",
            "redirect",
            "untrusted",
            "sandbox",
            "re-checked",
        ):
            assert needle in text, needle


# ---------------------------------------------------------------------------
# H. the HTML extractor, directly (no context needed)
# ---------------------------------------------------------------------------


class TestHtmlToText:
    def test_block_boundaries_become_newlines(self) -> None:
        out = html_to_text("<ul><li>one</li><li>two</li></ul>")
        assert out == "one\ntwo"

    def test_markup_whitespace_never_yields_blank_lines(self) -> None:
        out = html_to_text("<div></div>\n\n<p>a</p>\n\n\n<p>b</p>")
        assert out == "a\nb"

    def test_nested_skip_subtrees_survive_bad_markup(self) -> None:
        # Unclosed <script> would otherwise swallow the document; feed() ends
        # the subtree at EOF and the extraction still says what it saw.
        out = html_to_text("<p>before</p><script>var x = 1;")
        assert out == "before"

    def test_self_closing_break(self) -> None:
        assert html_to_text("a<br/>b") == "a\nb"


class TestPureEdges:
    def test_unparseable_address_text_is_refused(self) -> None:
        assert net_module._address_refusal("not-an-ip") == "not a parseable address"

    def test_idna_codec_failure_is_a_fault_not_a_crash(self) -> None:
        # A label past the IDNA length bound: httpx would refuse the URL first,
        # but the guard does not depend on who catches it first.
        with pytest.raises(net_module._Fault, match="internationalized"):
            net_module._normalize_host("ü" * 64 + ".example")

    async def test_the_real_resolver_seam_answers_addresses(self) -> None:
        # Everything else monkeypatches ``_resolve``; this pins the real one —
        # ``loop.getaddrinfo``'s tuple shape is exactly the thing a seam hides.
        # "localhost" comes from the hosts file, so no external DNS is needed.
        ips = await net_module._resolve("localhost", 80)
        assert ips, "localhost resolved to nothing"
        for ip in ips:
            assert net_module._address_refusal(ip) is not None  # all loopback


def test_policy_reads_snapshot_not_defaults(
    monkeypatch: pytest.MonkeyPatch, ws
) -> None:
    """The knob rule from T6.1: tool-private values come from *this run's* snapshot."""
    ctx = context(
        ws, net_snapshot(allowed=("a.test",), max_redirects=1, max_response_bytes=64)
    )
    policy = net_module._policy(ctx)
    assert policy.allowed_domains == ("a.test",)
    assert policy.max_redirects == 1
    assert policy.max_response_bytes == 64
    empty = net_module._policy(context(ws, make_snapshot(tools=tools_config({}))))
    assert empty.allowed_domains == ()  # schema default: deny all
