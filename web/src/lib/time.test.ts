import { describe, expect, it } from "vitest";

import {
  formatChatTime,
  formatRelative,
  stampFromIso,
  stripTimeSuffix,
} from "@/lib/time";
import type { ChatStamp } from "@/lib/time";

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

// —— the message time suffix (service contract, see lib/time.ts) ————————————————

describe("stripTimeSuffix", () => {
  const stamp = (
    year: number,
    month: number,
    day: number,
    hour: number,
    minute: number,
    epochMs: number,
  ): ChatStamp => ({ year, month, day, hour, minute, epochMs });

  it("removes the service's trailing line and parses the instant it names", () => {
    const text =
      "what time is it\n[Current time: 2026-12-20 14:32 (UTC+08:00) Sunday]";
    expect(stripTimeSuffix(text)).toEqual({
      text: "what time is it",
      stamp: stamp(
        2026,
        12,
        20,
        14,
        32,
        Date.UTC(2026, 11, 20, 14, 32) - 8 * 3600_000,
      ),
    });
  });

  it("reads a bare (UTC) as the zero offset and keeps the sign of negative ones", () => {
    const utc = stripTimeSuffix(
      "hi\n[Current time: 2026-01-01 00:00 (UTC) Thursday]",
    );
    expect(utc.stamp?.epochMs).toBe(Date.UTC(2026, 0, 1, 0, 0));
    const minus = stripTimeSuffix(
      "hi\n[Current time: 2026-07-04 23:05 (UTC-05:00) Saturday]",
    );
    expect(minus.stamp?.epochMs).toBe(
      Date.UTC(2026, 6, 4, 23, 5) + 5 * 3600_000,
    );
    const half = stripTimeSuffix(
      "hi\n[Current time: 2026-03-09 12:00 (UTC-02:30) Monday]",
    );
    expect(half.stamp?.epochMs).toBe(
      Date.UTC(2026, 2, 9, 12, 0) + 150 * 60_000,
    );
  });

  it("leaves text without a trailing line alone", () => {
    // The anchor is the end of the row: the service writes one line, after the
    // user's own words. Text merely containing the shape mid-message is the
    // user's paste and stays exactly as typed.
    const mid =
      "quote:\n[Current time: 2026-12-20 14:32 (UTC) Sunday]\nwhat did I paste?";
    expect(stripTimeSuffix(mid)).toEqual({ text: mid, stamp: null });
    expect(stripTimeSuffix("plain words")).toEqual({
      text: "plain words",
      stamp: null,
    });
  });
});

describe("formatChatTime", () => {
  // Wall fields and the comparison clock are built through the same local Date
  // constructor, so "same day/month/year" means the same thing on any host.
  const local = (
    year: number,
    month: number,
    day: number,
    hour: number,
    minute: number,
  ): ChatStamp => ({
    year,
    month,
    day,
    hour,
    minute,
    epochMs: new Date(year, month - 1, day, hour, minute).getTime(),
  });
  const now = (y: number, mo: number, d: number, h: number, mi: number) =>
    new Date(y, mo - 1, d, h, mi).getTime();

  it("trades the date part for 'today' on the current day", () => {
    expect(
      formatChatTime(local(2026, 12, 20, 14, 32), now(2026, 12, 20, 15, 0)),
    ).toBe("today 14:32");
  });

  it("drops only the year inside the current year (month never dropped)", () => {
    expect(
      formatChatTime(local(2026, 12, 19, 9, 5), now(2026, 12, 20, 0, 30)),
    ).toBe("12-19 09:05");
    expect(
      formatChatTime(local(2026, 11, 19, 9, 5), now(2026, 12, 20, 0, 30)),
    ).toBe("11-19 09:05");
    expect(
      formatChatTime(local(2025, 11, 19, 9, 5), now(2026, 12, 20, 0, 30)),
    ).toBe("2025-11-19 09:05");
  });

  it("pads minutes to two digits and carries no weekday", () => {
    expect(
      formatChatTime(local(2026, 12, 20, 8, 3), now(2026, 12, 20, 9, 0)),
    ).toBe("today 08:03");
  });
});

describe("stampFromIso", () => {
  it("reads the epoch and states browser-local wall fields", () => {
    const iso = "2026-01-01T00:00:00.000Z";
    const stamp = stampFromIso(iso);
    const day = new Date(iso);
    expect(stamp).toEqual({
      year: day.getFullYear(),
      month: day.getMonth() + 1,
      day: day.getDate(),
      hour: day.getHours(),
      minute: day.getMinutes(),
      epochMs: day.getTime(),
    });
  });

  it("yields nothing for an unparseable row", () => {
    expect(stampFromIso("not a date")).toBeNull();
  });
});
