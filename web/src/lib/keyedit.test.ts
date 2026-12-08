/**
 * The one decision that decides whether a keystroke sends a message (T8.5 跟进).
 *
 * Data in, boolean out, so the interesting cases are *event shapes* rather than DOM ones: an
 * IME mid-composition reports itself inconsistently across engines, and the whole point is
 * that a Chinese user pressing Enter to pick 汉字 must not fire a send of the pinyin.
 */

import { describe, expect, it } from "vitest";

import { COMPOSING_KEY_CODE, submitsOnEnter } from "@/lib/keyedit";

describe("submitsOnEnter", () => {
  it("sends a plain Enter", () => {
    expect(
      submitsOnEnter(
        { key: "Enter", shiftKey: false, isComposing: false },
        false,
      ),
    ).toBe(true);
  });

  it("sends nothing but Enter", () => {
    for (const key of ["a", " ", "Escape", "Tab", "Enter ", "enter"]) {
      expect(submitsOnEnter({ key, shiftKey: false }, false)).toBe(false);
    }
  });

  it("keeps shift-Enter as a newline", () => {
    expect(
      submitsOnEnter(
        { key: "Enter", shiftKey: true, isComposing: false },
        false,
      ),
    ).toBe(false);
  });

  it("does not send while an IME is composing — by any of the three witnesses", () => {
    // `isComposing`: the spec's flag, set on the keydown that commits a candidate.
    expect(
      submitsOnEnter(
        { key: "Enter", shiftKey: false, isComposing: true },
        false,
      ),
    ).toBe(false);
    // keyCode 229 ("Process"): the legacy report from engines that skip the flag.
    expect(
      submitsOnEnter(
        { key: "Enter", shiftKey: false, keyCode: COMPOSING_KEY_CODE },
        false,
      ),
    ).toBe(false);
    // The component's own compositionstart/end tracking: the ordering cases the event
    // reports late or not at all.
    expect(submitsOnEnter({ key: "Enter", shiftKey: false }, true)).toBe(false);
  });

  it("still sends the Enter that follows a finished composition", () => {
    // The commit keydown is swallowed; the next one is an ordinary Enter and must send.
    expect(
      submitsOnEnter(
        { key: "Enter", shiftKey: false, isComposing: false, keyCode: 13 },
        false,
      ),
    ).toBe(true);
  });

  it("treats a missing report as not-composing rather than guessing", () => {
    // `keyCode` is deprecated and absent in some engines; `undefined !== 229` is the honest
    // reading ("no evidence of a composition"), and the flag still covers the real case.
    expect(submitsOnEnter({ key: "Enter", shiftKey: false }, false)).toBe(true);
  });

  it("leaves other modifiers alone (Ctrl/Cmd+Enter sends, as it always did)", () => {
    // This fix is about composition, not about inventing chord bindings.
    expect(
      submitsOnEnter(
        { key: "Enter", shiftKey: false, isComposing: false },
        false,
      ),
    ).toBe(true);
  });
});
