import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";

import { ResetWorkspaceDialog } from "@/components/ResetWorkspaceDialog";
import type { ResetWorkspaceDialogProps } from "@/components/ResetWorkspaceDialog";
import type { WorkspaceResetView } from "@/types/generated/api";

/**
 * Static-markup contract of the reset dialog: the confirming card names the
 * destruction AND the survivor list (consent is to a fact list), the sending
 * phase renders every control inert (single send), the done card quotes the
 * server's numbers, and idle renders nothing at all.
 */

const noop = (): void => undefined;
const props = {
  onAsk: noop,
  onCancel: noop,
  onConfirm: noop,
  onClose: noop,
};

function render(
  phase: ResetWorkspaceDialogProps["phase"],
  over: Partial<ResetWorkspaceDialogProps> = {},
): string {
  return renderToStaticMarkup(
    <ResetWorkspaceDialog
      phase={phase}
      result={null}
      error={null}
      {...props}
      {...over}
    />,
  );
}

describe("ResetWorkspaceDialog", () => {
  it("idle renders nothing", () => {
    expect(render("idle")).toBe("");
  });

  it("confirming names what dies and what survives", () => {
    const html = render("confirming");
    expect(html).toContain("Reset this workspace?");
    expect(html).toContain("all files");
    expect(html).toContain("attachments/");
    expect(html).toContain("nothing deleted here can be recovered");
    expect(html).toContain('role="dialog"');
    expect(html).toContain("delete files &amp; stop container");
  });

  it("sending disables every control", () => {
    const html = render("sending");
    expect(html).toContain("resetting…");
    // both buttons disabled
    expect(html.match(/disabled=""/g)?.length).toBe(2);
    // the scrim's click-to-close is gone too: onClick={undefined} renders no handler
  });

  it("done quotes the server's numbers and kept list verbatim", () => {
    const view: WorkspaceResetView = {
      removed_entries: 42,
      container: "stopped",
      kept: ["attachments"],
    };
    const html = render("done", { result: view });
    expect(html).toContain("42");
    expect(html).toContain("stopped");
    expect(html).toContain("attachments");
    expect(html).not.toContain("resetting");
  });

  it("failed names the error and offers try-again", () => {
    const html = render("failed", { error: "cannot reach the service" });
    expect(html).toContain("Reset failed");
    expect(html).toContain("cannot reach the service");
    expect(html).toContain("try again");
  });

  it("failed without a message still says something", () => {
    const html = render("failed", { error: null });
    expect(html).toContain("the request did not complete");
  });
});
