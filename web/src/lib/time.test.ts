import { describe, expect, it } from "vitest";

import { formatRelative } from "@/lib/time";

const NOW = Date.parse("2026-11-30T12:00:00+00:00");
const at = (secondsAgo: number): string =>
  new Date(NOW - secondsAgo * 1000).toISOString();

describe("formatRelative", () => {
  it("buckets the recent scales into countdowns", () => {
    expect(formatRelative(at(30), NOW)).toBe("just now");
    expect(formatRelative(at(59), NOW)).toBe("just now");
    expect(formatRelative(at(60), NOW)).toBe("1m ago");
    expect(formatRelative(at(3599), NOW)).toBe("59m ago");
    expect(formatRelative(at(3600), NOW)).toBe("1h ago");
    expect(formatRelative(at(86399), NOW)).toBe("23h ago");
    expect(formatRelative(at(86400), NOW)).toBe("1d ago");
    expect(formatRelative(at(6 * 86400), NOW)).toBe("6d ago");
  });

  it("switches to the ISO day past a week", () => {
    expect(formatRelative(at(7 * 86400), NOW)).toBe("2026-11-23");
    expect(formatRelative(at(400 * 86400), NOW)).toBe("2025-10-26");
  });

  it("reads a clock-skewed future as 'just now', never a negative countdown", () => {
    // Server clocks and browser clocks differ. The negative age falls through the
    // first bucket comparison; no clamp is needed, and this pins that fact.
    expect(formatRelative(at(-120), NOW)).toBe("just now");
    expect(formatRelative(at(-400 * 86400), NOW)).toBe("just now");
  });

  it("renders empty for unparseable timestamps", () => {
    expect(formatRelative("not a date", NOW)).toBe("");
    expect(formatRelative("", NOW)).toBe("");
  });
});
