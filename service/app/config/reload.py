"""SIGHUP-triggered config reload — the ONLY reload trigger (§7, T1.8).

Why a signal and not an endpoint (plan §7, spelled out): with open
registration, any HTTP-reachable reload turns "replace the global
capability snapshot" into a DoS/churn surface observable by strangers.
SIGHUP only reaches the process its owner signals — which is exactly
ADR-015's "the changer is the operator": files change, review merges
them, `kill -HUP <pid>` publishes them.

Semantics provided here:

- coalescing: while one reload is in flight, further SIGHUPs are logged
  and skipped, never queued — the operator re-signal *after* the drain
  if they changed files again mid-reload (churn protection, matching the
  §7 rationale).
- result is LOUD in the log (plan §12: "日志打印 reload 结果"): success
  names both versions and the source count; refusal says the service is
  still serving the old snapshot and lists the error count.
- the store's own guarantees (keep-old-on-failure, gapless versions)
  mean nothing here needs rollback logic.
- `drain()` awaits the in-flight reload — used by tests and, later, by
  graceful shutdown (T13.5) so a SIGHUP racing shutdown cannot strand a
  half-published generation.

Wiring note: production installs this from the app lifespan (T5.2),
passing contributions from the plugin registrar (T12.5) and environ
from EnvSettings.

Audit note: reload outcomes also belong in `audit_log` (§6 "reload"
action) — an optional sink (:paramref:`SighupReloader.audit`) keeps that
side effect out of this module's dependency direction (`config` never
imports the DB layer) while still writing the row in-process at the one
place that knows the full report.

POSIX only: ``loop.add_signal_handler`` raises outside Linux/macOS, and
the deployment form is systemd on Linux (§8.4/D7) — the module imports
signal eagerly and lets ``install()`` surface the platform limit.
"""

from __future__ import annotations

import asyncio
import logging
import signal
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path

from app.config.merge import PluginContribution
from app.config.snapshot import ConfigStore, ReloadReport

log = logging.getLogger("app.config.reload")


class SighupReloader:
    """Binds SIGHUP on the running loop to ``store.reload(...)``.

    Construct after the store bootstraps, call :meth:`install` from the
    main thread while the loop is running, and keep the handle for
    shutdown (:meth:`drain`, :meth:`uninstall`).
    """

    def __init__(
        self,
        store: ConfigStore,
        *,
        repo_root: Path,
        config_dir: Path | None = None,
        environ: Mapping[str, str] | None = None,
        allow_local: bool = False,
        contributions: Sequence[PluginContribution] = (),
        audit: Callable[[ReloadReport], Awaitable[None]] | None = None,
    ) -> None:
        self._store = store
        self._repo_root = repo_root
        # resolved lazily in _reload_once so callers may pass either the
        # store's bootstrap layout or an explicit one
        self._config_dir = config_dir
        self._environ = environ
        self._allow_local = allow_local
        self._contributions = contributions
        # T2.6: audit sink (lifespan passes a closure over AuditRepo so
        # the config layer keeps not importing the db layer).
        self._audit = audit
        #: Post-reload collaborators (T6.8: the sandbox's limits). Registered by the
        #: assembly, never by the config layer — which is exactly why they exist: a
        #: long-lived object that reads a per-generation value has to be *told* it
        #: changed, and the reloader is the only component that knows a generation was
        #: accepted. Like ``audit``, a failure here cannot flip the outcome (the new
        #: snapshot is already serving); it is logged against the collaborator's name.
        self._after: list[tuple[str, Callable[[ReloadReport], Awaitable[None]]]] = []
        self._task: asyncio.Task[ReloadReport] | None = None
        self._installed_loop: asyncio.AbstractEventLoop | None = None
        self.last_report: ReloadReport | None = None

    # -- lifecycle -----------------------------------------------------------

    def install(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Attach the handler (running, main-thread, POSIX loop)."""
        loop = loop or asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGHUP, self._fire)
        self._installed_loop = loop

    def uninstall(self) -> None:
        """Restore the default disposition; safe to call when not installed."""
        if self._installed_loop is not None:
            self._installed_loop.remove_signal_handler(signal.SIGHUP)
            self._installed_loop = None

    # -- signal path -----------------------------------------------------------

    def add_after_reload(
        self, hook: Callable[[ReloadReport], Awaitable[None]], *, name: str = "hook"
    ) -> None:
        """Register a collaborator to notify after an accepted reload.

        Call it before :meth:`install` (the assembly's order): a signal that lands
        while a hook is being added would otherwise notify a list the caller believes
        is still empty. Nothing here is thread-safe by design — the reloader only ever
        runs on the loop it was installed on.
        """
        self._after.append((name, hook))

    def _fire(self) -> None:  # loop signal callback: sync, must stay fast
        if self._task is not None and not self._task.done():
            log.warning(
                "config reload already in flight — SIGHUP skipped "
                "(re-send after it completes if files changed "
                "again)"
            )
            return
        assert self._installed_loop is not None
        self._task = self._installed_loop.create_task(self._reload_once())

    async def _reload_once(self) -> ReloadReport:
        report = await self._store.reload(
            repo_root=self._repo_root,
            config_dir=self._config_dir,
            environ=self._environ,
            allow_local=self._allow_local,
            contributions=self._contributions,
        )
        self.last_report = report
        if self._audit is not None:
            # Audit failures must not flip the reload outcome: the log
            # lines below are the operator-facing truth, and a broken
            # trail is itself reported loudly.
            try:
                await self._audit(report)
            except Exception:
                log.exception("audit sink failed for reload report")
        if report.ok:
            log.info(
                "config reloaded: version %d -> %d (%d source files,"
                " %d warning finding(s))",
                report.previous_version,
                report.version or -1,
                len(self._store.current.sources),
                sum(1 for i in report.issues if i.level == "warning"),
            )
            for name, hook in self._after:
                # Runs only on the accepted path: a refused reload left the old
                # snapshot serving, so notifying collaborators would tell a long-lived
                # object to adopt limits nobody approved. Same non-negotiable rule as
                # the audit sink — a broken hook does not change the outcome, because
                # the store already moved and rolling it back here would be a worse
                # lie than one stale component plus an exception in the log.
                try:
                    await hook(report)
                except Exception:
                    log.exception("after-reload hook failed: %s", name)
        else:
            log.error(
                "config reload REFUSED — still serving v%d; %d "
                "error finding(s), first: %s",
                report.previous_version,
                sum(1 for i in report.issues if i.level == "error"),
                _first_problem(report),
            )
        return report

    @property
    def pending(self) -> bool:
        """True while a signal-triggered reload is in flight."""
        return self._task is not None and not self._task.done()

    async def drain(self) -> ReloadReport | None:
        """Await the in-flight reload (if any); return its report."""
        if self._task is None:
            return self.last_report
        try:
            return await self._task
        finally:
            self._task = None


def _first_problem(report: ReloadReport) -> str:
    for issue in report.issues:
        if issue.level == "error":
            return f"{issue.source}: {issue.message}"
    return "(no error-level finding — rejected by the swap guard)"
