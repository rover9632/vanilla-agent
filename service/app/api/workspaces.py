"""Workspace browse routes (§7, M17/T17.3–T17.6).

One per-user workspace directory (``<DATA_DIR>/workspaces/<user_id>/``,
bind-mounted at ``/work`` in the user's sandbox container — ADR-005/006)
gets a **read-only** HTTP surface: state, a lazy per-directory file list,
a preview triage, and raw bytes as downloads — plus the one destructive
verb (§7's reset). The whole design rests on two existing guarantees:

* **the path door is :mod:`app.workspace.paths`, unchanged.** Every read
  resolves through ``WorkspacePaths.resolve`` (realpath containment);
  nothing here concatenates a ``Path`` from caller input, and no response
  ever echoes a host location (§8.6 — the caller's own relative spelling
  is the only path text that comes back).
* **identity is the principal, always.** There is no ``user_id`` query
  parameter to forge; the workspace root derives from
  ``principal.user_id`` alone, so cross-user reads are structurally
  impossible rather than filtered (§8.2).

The status surface reports the sandbox from the **live seam**, not the
DB ``workspace`` row: nothing writes that row today (provisioning is
lazy in the sandbox layer), so reading it would be reading a lie. Image,
network mode, and the TTL/idle numbers are *deployment configuration* —
they come from the live config snapshot per-request (a SIGHUP moves
them for the next call, same posture as the attachments limits), while
presence comes from the substrate. A deployment that declared
``SANDBOX_MODE=off`` and one whose docker daemon went missing both
answer 200 with an honest ``sandbox`` value; neither 500s, because the
file list needs no container at all (ADR-006).

``GET /file`` deliberately has **no ``response_model``**: it streams
bytes, and the codegen completeness guard (test_typescript_codegen)
skips exactly those routes.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app.auth.deps import AuthedPrincipal
from app.config.schema import NetworkMode, SandboxConfig
from app.sandbox.base import Sandbox, SandboxError, resolve_sandbox_image
from app.workspace.paths import WorkspacePaths


class WorkspaceStateView(BaseModel):
    """The §7 status shape: substrate facts + deployment posture.

    ``sandbox`` is the union of every answer the seam can give plus the
    wiring states: ``disabled`` (no seam in this process — declared or
    downgraded), ``unknown`` (a seam exists but the substrate refused —
    the *message* stays in the service log, never in the body), and the
    container's own ``absent``/``running``/``stopped``. ``root_exists``
    is a pure read: visiting this page never provisions the directory.
    """

    sandbox: Literal["disabled", "absent", "running", "stopped", "unknown"]
    #: Config-resolved image reference (display only — which image *new*
    #: containers get; existing ones may predate a reload, docs/sandbox.md §5).
    image: str
    network_mode: str
    #: Only ever set when a container exists; a display handle, never parsed.
    container_ref: str | None = None
    idle_ttl_s: float
    max_live_containers: int
    root_exists: bool


def build_router(
    *,
    data_dir: Path,
    get_sandbox: Callable[[], Sandbox | None],
    get_limits: Callable[[], SandboxConfig],
) -> APIRouter:
    """The §7 workspace pair (this slice: status; files/preview/file/reset
    join as T17.4–T17.6 land). Mounted under ``/api/v1`` by ``app.main``;
    the reads are cookie-authed like every route, the POSTs ride the CSRF
    gate (§8.3). ``get_limits``/``get_sandbox`` are live-read per request —
    the attachments ``get_limits`` pattern — so a reload moves the posture
    for the next call and tests can inject a seam double."""
    router = APIRouter()

    @router.get("/workspaces/current", response_model=WorkspaceStateView)
    async def workspace_state(
        principal: AuthedPrincipal,
    ) -> WorkspaceStateView:
        cfg = get_limits()
        # ensure=False: a status read never has write effects (§8.11's
        # zero-config-write discipline, applied to the workspace tree).
        paths = WorkspacePaths.for_user(data_dir, principal.user_id, ensure=False)
        image, _source = resolve_sandbox_image(cfg.image_tag)
        view_config = {
            "image": image,
            "network_mode": NetworkMode(cfg.network_mode).value,
            "idle_ttl_s": cfg.idle_ttl_s,
            "max_live_containers": cfg.max_live_containers,
        }
        sandbox = get_sandbox()
        if sandbox is None:
            return WorkspaceStateView(
                sandbox="disabled",
                root_exists=paths.root.is_dir(),
                **view_config,
            )
        try:
            state = await sandbox.state(paths)
        except SandboxError:
            # Substrate unreachable: a degraded *view*, not a failed
            # request — docker's stderr belongs in the service log (the
            # §7 sanitization rule), and the file list below still works.
            return WorkspaceStateView(
                sandbox="unknown",
                root_exists=paths.root.is_dir(),
                **view_config,
            )
        return WorkspaceStateView(
            sandbox=state.state,
            container_ref=state.container_ref,
            root_exists=paths.root.is_dir(),
            **view_config,
        )

    return router
