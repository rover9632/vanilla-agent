"""T6.3: the seam types, the size/image consumption of settings.sandbox,
and the protocol conformance of the implementations.

The shipped config's strict posture (network ``none``, §13-D8) is asserted
*through the loader path* here — SandboxConfig defaults plus
``from_config`` — because that is the exact code T6.4's container flags
will read.
"""

from __future__ import annotations

import pytest

from app.config.schema import NetworkMode, SandboxConfig
from app.core.env import DEFAULT_SANDBOX_IMAGE
from app.sandbox.base import (
    TIMEOUT_EXIT_CODE,
    ExecResult,
    Sandbox,
    SandboxError,
    SandboxLimits,
    parse_size_spec,
    resolve_sandbox_image,
    sandbox_limits,
)
from app.sandbox.fake import FakeSandbox, fake_limits


class TestParseSizeSpec:
    @pytest.mark.parametrize(
        ("spec", "expected"),
        [
            ("4096", 4096),
            ("2g", 2 * 1024**3),
            ("2G", 2 * 1024**3),
            ("512mb", 512 * 1024**2),
            ("1k", 1024),
            ("3tb", 3 * 1024**4),
            (" 2g ", 2 * 1024**3),
            ("0", 0),
            # The schema grammar allows a trailing "b" after the unit, so
            # "2gb" is the same value spelled differently — accept it here
            # too rather than disagreeing with SizeSpecStr.
            ("2gb", 2 * 1024**3),
        ],
    )
    def test_accepts_the_size_spec_grammar(self, spec: str, expected: int) -> None:
        assert parse_size_spec(spec) == expected

    @pytest.mark.parametrize("spec", ["", "g", "2g2", "1.5g", "-2", "2x", "2 2", "kb"])
    def test_rejects_everything_else(self, spec: str) -> None:
        with pytest.raises(SandboxError, match="not a size spec"):
            parse_size_spec(spec)


class TestResolveImage:
    def test_config_tag_wins_over_env(self) -> None:
        image, source = resolve_sandbox_image(
            "vanilla-agent/sandbox:2026-12", "registry.internal/other:1"
        )
        assert image == "vanilla-agent/sandbox:2026-12"
        assert source == "settings.sandbox.image_tag"

    def test_blank_config_tag_falls_through_to_env(self) -> None:
        image, source = resolve_sandbox_image("  ", "registry.internal/other:1")
        assert image == "registry.internal/other:1"
        assert source == "env SANDBOX_IMAGE"

    def test_env_at_default_is_reported_as_default(self) -> None:
        image, source = resolve_sandbox_image(None, DEFAULT_SANDBOX_IMAGE)
        assert image == DEFAULT_SANDBOX_IMAGE
        assert source == "default"


class TestSandboxLimits:
    def test_shipped_defaults_are_the_strict_posture(self) -> None:
        # Mirrors config/settings.yaml (T1.5) — the numbers here are the
        # test_shipped_config-pinned defaults, consumed, not re-decided.
        limits = SandboxLimits.from_config(SandboxConfig())
        assert limits.network_mode is NetworkMode.NONE
        assert limits.memory_bytes == 2 * 1024**3
        assert limits.cpus == 1.0
        assert limits.pids_limit == 256
        assert limits.max_live_containers == 8
        assert limits.idle_ttl_s == 900.0
        assert limits.image == DEFAULT_SANDBOX_IMAGE

    def test_config_image_tag_overrides_env_image(self) -> None:
        cfg = SandboxConfig(image_tag="vanilla-agent/sandbox:pinned")
        limits = SandboxLimits.from_config(cfg, env_image="registry.internal/x:1")
        assert limits.image == "vanilla-agent/sandbox:pinned"
        assert limits.image_source == "settings.sandbox.image_tag"

    def test_string_network_mode_from_yaml_is_resolved(self) -> None:
        # The wire form in settings.yaml is a plain string; validation is
        # what turns it into the enum the consumed form guarantees, so T6.4
        # can switch on it exhaustively.
        cfg = SandboxConfig.model_validate({"network_mode": "internal"})
        assert SandboxLimits.from_config(cfg).network_mode is NetworkMode.INTERNAL

    def test_sandbox_limits_reads_the_snapshot_structurally(self) -> None:
        class _Snapshot:
            settings = type("_Settings", (), {"sandbox": SandboxConfig()})()

        limits = sandbox_limits(_Snapshot())
        assert limits.network_mode is NetworkMode.NONE

    def test_sandbox_limits_refuses_a_non_config_shape(self) -> None:
        with pytest.raises(SandboxError, match="settings.sandbox"):
            sandbox_limits(object())


class TestExecResult:
    def test_ok_is_both_clean_exit_and_no_timeout(self) -> None:
        assert ExecResult(exit_code=0, stdout="", stderr="").ok
        assert not ExecResult(exit_code=1, stdout="", stderr="x").ok
        assert not ExecResult(
            exit_code=0, stdout="partial", stderr="", timed_out=True
        ).ok


class TestProtocol:
    def test_fake_conforms_at_runtime(self) -> None:
        # runtime_checkable Protocol: method *presence*, which is exactly the
        # assembly-time assertion T6.8 will make before handing a sandbox in.
        assert isinstance(FakeSandbox(limits=fake_limits()), Sandbox)

    def test_partial_object_does_not_conform(self) -> None:
        class _OnlyExec:
            async def exec(self, *_args: object, **_kwargs: object) -> ExecResult:
                raise NotImplementedError

        assert not isinstance(_OnlyExec(), Sandbox)


class TestTimeoutConvention:
    def test_exit_code_matches_the_documented_constant(self) -> None:
        assert TIMEOUT_EXIT_CODE == 124
