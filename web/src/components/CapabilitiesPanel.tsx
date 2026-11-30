"use client";

/**
 * The `/capabilities` sidebar section (T5.5's 侧栏).
 *
 * The panel is **presentational and exhaustive-by-omission**: its props are the typed
 * `CapabilitiesResponse`, and it renders the named fields of that shape and nothing
 * else — no `JSON.stringify` of a section, no spreading of unknown props into text.
 * That is what §7's 脱敏口径 means one layer further out: the service already withholds
 * config versions, source hashes, MCP command lines, and hook matchers from this
 * response, and a frontend that dumped "whatever came back" would re-expose every field
 * a *future* server adds before anyone decides the client may show it. The test pins
 * exactly this: a fixture with extra unknown fields (simulating such a response) renders
 * none of them, and no `.yaml` path or 64-hex digest appears in the DOM.
 *
 * "Can I call it, and does it ask first" is the whole product of this panel:
 * `requires_approval` on a tool is the user's real question, so it is a badge, not a
 * footnote.
 */

import type { CapabilitiesResponse } from "@/types/generated/api";
import type { CapabilitiesStatus } from "@/lib/useCapabilities";

export interface CapabilitiesPanelProps {
  status: CapabilitiesStatus;
  error: string | null;
  data: CapabilitiesResponse | null;
  onRetry: () => void;
}

function Section({
  title,
  empty,
  items,
}: {
  title: string;
  empty: string;
  /** null = "this capability group is empty"; a rendered list otherwise. Passed as a
   *  named prop rather than as `children` so the empty test is exact (children-as-slot
   *  would have to distinguish falsey-but-present from absent). */
  items: React.ReactNode | null;
}) {
  return (
    <section className="mt-2">
      <h3 className="text-[11px] font-semibold uppercase tracking-wide text-stone-500">
        {title}
      </h3>
      {items === null ? (
        <p className="mt-1 text-xs text-stone-400">{empty}</p>
      ) : (
        <ul className="mt-1 flex flex-col gap-1.5">{items}</ul>
      )}
    </section>
  );
}

function ApprovalBadge() {
  return (
    <span className="ml-1 shrink-0 rounded-full border border-amber-300 bg-amber-50 px-1.5 py-px text-[10px] text-amber-800">
      approval required
    </span>
  );
}

export function CapabilitiesPanel({
  status,
  error,
  data,
  onRetry,
}: CapabilitiesPanelProps) {
  if (status === "loading") {
    return <p className="text-xs text-stone-400">loading capabilities…</p>;
  }
  if (status === "failed" || data === null) {
    return (
      <div className="flex items-center justify-between gap-2 text-xs text-stone-500">
        <span className="min-w-0 truncate">
          capabilities unavailable{error === null ? "" : ` — ${error}`}
        </span>
        <button type="button" onClick={onRetry} className="shrink-0 underline">
          retry
        </button>
      </div>
    );
  }

  return (
    <div>
      <Section
        title={`Tools (${data.tools.length})`}
        empty="no tools are enabled"
        items={
          data.tools.length === 0
            ? null
            : data.tools.map((tool) => (
                <li key={tool.name} className="text-xs">
                  <span className="font-mono text-stone-800">{tool.name}</span>
                  {tool.requires_approval ? <ApprovalBadge /> : null}
                  <p className="text-stone-500">{tool.description}</p>
                </li>
              ))
        }
      />
      <Section
        title={`Skills (${data.skills.length})`}
        empty="no skills are installed"
        items={
          data.skills.length === 0
            ? null
            : data.skills.map((skill) => (
                <li key={skill.slug} className="text-xs">
                  <span className="text-stone-800">{skill.name}</span>
                  <p className="text-stone-500">{skill.description}</p>
                  {skill.when_to_use !== null ? (
                    <p className="text-stone-400">when: {skill.when_to_use}</p>
                  ) : null}
                </li>
              ))
        }
      />
      <Section
        title={`Agents (${data.agents.length})`}
        empty="no subagents are defined"
        items={
          data.agents.length === 0
            ? null
            : data.agents.map((agent) => (
                <li key={agent.slug} className="text-xs">
                  <span className="text-stone-800">{agent.name}</span>
                  <span className="ml-1 font-mono text-[10px] text-stone-400">
                    {agent.slug}
                  </span>
                  <p className="text-stone-500">{agent.description}</p>
                </li>
              ))
        }
      />
    </div>
  );
}
