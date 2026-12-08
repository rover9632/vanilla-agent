import { afterEach, describe, expect, it, vi } from "vitest";

import {
  blockLanguage,
  copyText,
  nodeText,
  writeClipboard,
} from "@/lib/codetext";

describe("nodeText / copyText", () => {
  it("concatenates strings and numbers", () => {
    expect(nodeText("a")).toBe("a");
    expect(nodeText(42)).toBe("42");
    expect(nodeText(["x", "y"])).toBe("xy");
  });

  it("recurses through an element tree (what a highlighter would nest)", () => {
    const tree = {
      props: {
        children: [
          { props: { children: "print(" } },
          { props: { children: ["'", "hi", "'"] } },
          { props: { children: ")" } },
        ],
      },
    };
    expect(nodeText(tree)).toBe("print('hi')");
  });

  it("ignores nodes without text (null, booleans, foreign objects)", () => {
    expect(nodeText(null)).toBe("");
    expect(nodeText(undefined)).toBe("");
    expect(nodeText({ toString: () => "sneaky" })).toBe("");
  });

  it("copyText strips exactly one trailing newline", () => {
    // fenced blocks always end with \n; copied code should not, and code that
    // genuinely ends in blank lines keeps all but the last.
    expect(copyText("echo\n")).toBe("echo");
    expect(copyText("echo\n\n")).toBe("echo\n");
    expect(copyText("echo")).toBe("echo");
  });
});

describe("blockLanguage", () => {
  /** The shape react-markdown hands the `pre` override: a `code` element whose className
   *  carries the fence's info string and whose children are the text. */
  const code = (className: string | undefined, text: unknown = "ls -a") => ({
    props: { className, children: text },
  });

  it("reads the fence's language off the code element", () => {
    expect(blockLanguage(code("language-bash"))).toBe("bash");
    expect(blockLanguage(code("hljs language-python"))).toBe("python");
  });

  it("lowercases and otherwise leaves the word alone", () => {
    // No alias table: `sh` is not rewritten to `bash`, and `Shell` is not corrected. The
    // label is what the model wrote, so it can never disagree with the fence.
    expect(blockLanguage(code("language-Python"))).toBe("python");
    expect(blockLanguage(code("language-sh"))).toBe("sh");
  });

  it("finds it one level down (a wrapper element, or a highlighted token tree)", () => {
    expect(blockLanguage([code(undefined, "x"), code("language-json")])).toBe(
      "json",
    );
    expect(
      blockLanguage({
        props: {
          children: [code("language-yaml", { props: { children: "a: 1" } })],
        },
      }),
    ).toBe("yaml");
  });

  it("returns null for an unlabelled fence and for nothing to read", () => {
    expect(blockLanguage(code(undefined))).toBeNull();
    expect(blockLanguage(code(""))).toBeNull();
    expect(blockLanguage(code("language-"))).toBeNull();
    expect(blockLanguage(code("not-a-language-class"))).toBeNull();
    expect(blockLanguage("plain string")).toBeNull();
    expect(blockLanguage(null)).toBeNull();
    expect(blockLanguage(undefined)).toBeNull();
  });

  it("does not invent a language from a non-string className", () => {
    // An array className (a class list from another renderer) is legal React but not a
    // string: no crash, no label.
    expect(
      blockLanguage({ props: { className: ["language-bash"] } }),
    ).toBeNull();
  });
});

describe("writeClipboard", () => {
  const textarea = () => {
    const node = {
      value: "",
      style: {} as Record<string, string>,
      focus: vi.fn(),
      select: vi.fn(),
      remove: vi.fn(),
    };
    return node;
  };

  function stubDom(init: {
    clipboard?: { writeText: (text: string) => Promise<void> } | undefined;
    execCommand?: ((command: string) => boolean) | undefined;
    /** Whether the document has a focused element to hand focus back to. */
    active?: boolean;
  }) {
    const node = textarea();
    const created: unknown[] = [];
    const appended: unknown[] = [];
    const removed: unknown[] = [];
    const doc = {
      createElement: (tag: string) => {
        created.push(tag);
        return node;
      },
      body: {
        appendChild: (child: unknown) => {
          appended.push(child);
          return child;
        },
      },
      execCommand:
        init.execCommand === undefined ? undefined : vi.fn(init.execCommand),
      activeElement:
        init.active === false
          ? null
          : ({ focus: vi.fn(), isConnected: true } as unknown as HTMLElement),
    };
    // `area.remove()` is what the finally block calls; recorded separately from `appended`
    // so "it was attached, and it was taken away" are two assertions instead of one cancelling
    // out the other.
    node.remove = vi.fn(() => {
      removed.push(node);
    });
    vi.stubGlobal("document", doc);
    vi.stubGlobal(
      "navigator",
      init.clipboard === undefined ? {} : { clipboard: init.clipboard },
    );
    return { node, created, appended, removed, doc };
  }

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("uses the clipboard API where it exists, and never touches the DOM", async () => {
    // No parameter named: the assertion below is on the call, and eslint's unused-args rule
    // does not honour a leading underscore.
    const writeText = vi.fn(() => Promise.resolve());
    const { created } = stubDom({ clipboard: { writeText } });
    await expect(writeClipboard("ls -a")).resolves.toBe(true);
    expect(writeText).toHaveBeenCalledWith("ls -a");
    expect(created).toEqual([]);
  });

  it("falls back to a selection copy on an insecure origin", async () => {
    // Plain-http LAN access has no `navigator.clipboard` at all — the case the button was
    // silently dead in. The fallback must carry the *same* text.
    const { node, created, appended, removed } = stubDom({
      clipboard: undefined,
      execCommand: (command) => command === "copy",
    });
    await expect(writeClipboard("git status")).resolves.toBe(true);
    expect(created).toEqual(["textarea"]);
    expect(node.value).toBe("git status");
    expect(node.select).toHaveBeenCalled();
    // Attached, then taken away: no helper node left in the document per click.
    expect(appended).toEqual([node]);
    expect(removed).toEqual([node]);
  });

  it("falls back when the clipboard API rejects", async () => {
    const writeText = vi.fn(async () => {
      throw new Error("NotAllowedError");
    });
    const execCommand = vi.fn(() => true);
    stubDom({ clipboard: { writeText }, execCommand });
    await expect(writeClipboard("x")).resolves.toBe(true);
    expect(writeText).toHaveBeenCalled();
    expect(execCommand).toHaveBeenCalledWith("copy");
  });

  it("hands focus back to whatever was focused before", async () => {
    // The fallback needs a focused, selected element, so a copy would otherwise move the
    // caret out from under a keyboard user on every click — and on an insecure origin the
    // fallback is the only path there is.
    const { doc } = stubDom({
      clipboard: undefined,
      execCommand: () => true,
    });
    await expect(writeClipboard("x")).resolves.toBe(true);
    expect(
      (doc.activeElement as { focus: () => void }).focus,
    ).toHaveBeenCalled();

    const none = stubDom({
      clipboard: undefined,
      execCommand: () => true,
      active: false,
    });
    await expect(writeClipboard("x")).resolves.toBe(true);
    expect(none.removed).toEqual([none.node]);
  });

  it("reports failure instead of pretending, and removes its helper either way", async () => {
    const refused = stubDom({ clipboard: undefined, execCommand: () => false });
    await expect(writeClipboard("x")).resolves.toBe(false);
    expect(refused.removed).toEqual([refused.node]);

    const thrown = stubDom({
      clipboard: undefined,
      execCommand: () => {
        throw new Error("not implemented");
      },
    });
    await expect(writeClipboard("x")).resolves.toBe(false);
    // The throw path still cleans up — a leaked off-screen textarea is focusable.
    expect(thrown.removed).toEqual([thrown.node]);
  });

  it("says no when there is no document at all", async () => {
    vi.stubGlobal("navigator", {});
    vi.stubGlobal("document", undefined);
    await expect(writeClipboard("x")).resolves.toBe(false);
  });
});
