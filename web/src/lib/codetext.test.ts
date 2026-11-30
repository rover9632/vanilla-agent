import { describe, expect, it } from "vitest";

import { copyText, nodeText } from "@/lib/codetext";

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
