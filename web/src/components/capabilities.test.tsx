import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

import { CapabilitiesPanel } from "@/components/CapabilitiesPanel";
import type { CapabilitiesResponse } from "@/types/generated/api";

/**
 * Rendering assertions via `renderToStaticMarkup`, not a DOM shim: the panel's contract
 * is *what appears in the markup*, and static rendering returns exactly that string.
 * (T5.4's vitest config predicted "component tests will need jsdom" — they do not, as
 * long as the assertions stay about the initial render; a click-driven test would opt
 * that file into the DOM environment itself. Do not write the magic comment that does
 * the opting anywhere in a passing file's prose, either — vitest's scanner is regex-wide
 * and this suite paid for that lesson once already.)
 *
 * The fixture is adversarial on purpose: a server that *did* leak config paths or digests
 * — or that added fields in a future version — would surface them through any renderer
 * that dumped objects or spread unknown props. This fixture catches both.
 */

const SHA = "a3f5b7c9d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8";

const fixture = {
  tools: [
    {
      name: "read_file",
      description: "read a workspace file",
      requires_approval: false,
    },
    {
      name: "bash",
      description: "run a shell command",
      requires_approval: true,
    },
  ],
  skills: [
    {
      slug: "pdf",
      name: "PDF",
      description: "work with pdf files",
      when_to_use: "when the user attaches a document",
    },
    {
      slug: "none",
      name: "Quiet",
      description: "a skill without guidance",
      when_to_use: null,
    },
  ],
  agents: [
    { slug: "explore", name: "Explore", description: "search the workspace" },
  ],
  // Fields the *current* wire model does not have: simulating a future server, to pin
  // that the panel renders its named fields and never "whatever came back".
  config_source_sha256: SHA,
  settings_path: `config/settings.yaml`,
  mcp_command: "npx @example/mcp-server --token ${env:TOKEN}",
} as unknown as CapabilitiesResponse;

function render(
  overrides: Partial<Parameters<typeof CapabilitiesPanel>[0]> = {},
) {
  return renderToStaticMarkup(
    <CapabilitiesPanel
      status="ready"
      error={null}
      data={fixture}
      onRetry={() => {}}
      {...overrides}
    />,
  );
}

describe("CapabilitiesPanel", () => {
  it("renders the names, descriptions, and the approval badge", () => {
    const html = render();
    expect(html).toContain("read_file");
    expect(html).toContain("run a shell command");
    expect(html).toContain("approval required");
    expect(html).toContain("when the user attaches a document");
    expect(html).toContain("Explore");
    expect(html).toContain("search the workspace");
    // counts in the section headers = the full sets arrived
    expect(html).toContain("Tools (2)");
    expect(html).toContain("Skills (2)");
    expect(html).toContain("Agents (1)");
  });

  it("badges only the tools that ask first", () => {
    const html = render();
    expect(html.match(/approval required/g)).toHaveLength(1);
  });

  it("omits when_to_use rather than printing null", () => {
    const html = render();
    expect(html).not.toContain("null");
  });

  it("keeps §7's redaction口径 in the DOM: no yaml paths, no digests, no command lines", () => {
    const html = render();
    expect(html).not.toMatch(/\.yaml/);
    expect(html).not.toMatch(/[0-9a-f]{32,}/i);
    expect(html).not.toContain("sha256");
    expect(html).not.toContain("mcp");
    expect(html).not.toContain("${env:");
    expect(html).not.toContain("config/");
  });

  it("renders empty groups with words, not a bare zero", () => {
    const html = render({
      data: { tools: [], skills: [], agents: [] } as CapabilitiesResponse,
    });
    expect(html).toContain("no tools are enabled");
    expect(html).toContain("no skills are installed");
    expect(html).toContain("no subagents are defined");
  });

  it("offers retry on failure and names the error", () => {
    const html = render({ data: null, status: "failed", error: "boom" });
    expect(html).toContain("capabilities unavailable");
    expect(html).toContain("boom");
    expect(html).toContain("retry");
  });

  it("is quiet while loading", () => {
    expect(render({ data: null, status: "loading" })).toContain(
      "loading capabilities",
    );
  });
});
