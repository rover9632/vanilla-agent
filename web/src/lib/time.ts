/**
 * Time for the two surfaces that speak about it: the thread sidebar's relative
 * stamps (T5.5), and the chat's per-message timestamp (the wall-clock line the
 * service appends to every user row — `app.agent.context.format_time_suffix`).
 *
 * Pure and clock-injected rather than `Intl.*Format`: the exact wording is ours
 * to pin in a test, and a locale-dependent string would make the render
 * assertion drift with the runtime's language. Dates older than a week fall back
 * to the ISO day in the sidebar — the ordering matters more than the countdown
 * there, and `2026-11-13` sorts in your head.
 */

const MINUTE_S = 60;
const HOUR_S = 3600;
const DAY_S = 86400;
const WEEK_S = 7 * DAY_S;

/** `now` is epoch-ms, injectable so a test never depends on the wall clock. */
export function formatRelative(iso: string, now: number = Date.now()): string {
  const at = Date.parse(iso);
  if (Number.isNaN(at)) return "";
  const ageS = Math.floor((now - at) / 1000);
  // A clock-skewed future timestamp goes negative and lands in the first bucket, so
  // "just now" is the honest reading with no clamp to write (an earlier `max(0, …)`
  // was dead: negatives were already `< MINUTE_S`).
  if (ageS < MINUTE_S) return "just now";
  if (ageS < HOUR_S) return `${Math.floor(ageS / MINUTE_S)}m ago`;
  if (ageS < DAY_S) return `${Math.floor(ageS / HOUR_S)}h ago`;
  if (ageS < WEEK_S) return `${Math.floor(ageS / DAY_S)}d ago`;
  const day = new Date(at);
  const month = String(day.getUTCMonth() + 1).padStart(2, "0");
  const dom = String(day.getUTCDate()).padStart(2, "0");
  return `${day.getUTCFullYear()}-${month}-${dom}`;
}

// —— the message time suffix (service → model → strip for display) ————————————————

/**
 * Mirrors `app.agent.context.format_time_suffix`: one line, minute resolution,
 * explicit offset, English weekday. The weekday is for the model's arithmetic;
 * the display drops it, so this parser reads the fields and ignores the name
 * (trusting the date over the day-of-week word). A naive match is enough for a
 * strip: the service only ever writes this shape at the very end of a row's
 * text, and user text that merely *contains* the shape mid-message is left
 * alone by the `$` anchor.
 */
const TIME_SUFFIX_RE =
  /\n?\[Current time: (\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}) \((?:UTC(?:([+-])(\d{2}):(\d{2}))?)\) [A-Za-z]+\]$/;

/** A wall-clock instant as stated, plus the epoch it names. `epochMs` makes the
 *  ≤5-minute gap rule comparable across sources (suffix line or `created_at`). */
export interface ChatStamp {
  year: number;
  /** 1–12, as the suffix spells it. */
  month: number;
  day: number;
  hour: number;
  minute: number;
  epochMs: number;
}

const MINUTE_MS = 60_000;

/** The suffix line removed and its instant parsed out — or `null` when the row
 *  carries no (or an unparseable) suffix, in which case the caller falls back to
 *  the row's `created_at`. */
export function stripTimeSuffix(text: string): {
  text: string;
  stamp: ChatStamp | null;
} {
  const match = TIME_SUFFIX_RE.exec(text);
  if (match === null) return { text, stamp: null };
  const [, year, month, day, hour, minute, sign, offH, offM] = match;
  const parts = {
    year: Number(year),
    month: Number(month),
    day: Number(day),
    hour: Number(hour),
    minute: Number(minute),
  };
  // `Date.UTC` reads the stated fields as UTC; subtracting the stated offset
  // turns that into the real instant (fields − offset = UTC). A missing offset
  // is the zero offset: the service spells UTC that way.
  const offsetMs =
    sign === undefined
      ? 0
      : (sign === "-" ? -1 : 1) *
        (Number(offH) * 60 + Number(offM)) *
        MINUTE_MS;
  const epochMs =
    Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute) -
    offsetMs;
  return { text: text.slice(0, match.index), stamp: { ...parts, epochMs } };
}

/** The same stamp read from an ISO `created_at`, in the browser's zone — the
 *  fallback for rows written before the suffix existed. `null` for garbage. */
export function stampFromIso(iso: string): ChatStamp | null {
  const at = Date.parse(iso);
  if (Number.isNaN(at)) return null;
  const day = new Date(at);
  return {
    year: day.getFullYear(),
    month: day.getMonth() + 1,
    day: day.getDate(),
    hour: day.getHours(),
    minute: day.getMinutes(),
    epochMs: at,
  };
}

/**
 * The chat's one-line timestamp, minute at most and never a weekday:
 * `today 14:32` on the browser's day, `12-20 14:32` inside the browser's year
 * (the month is never dropped — a bare `20 14:32` reads as a time, not a date),
 * and the full ISO date before that. The message's own stated fields are what
 * render (a +08 host's "14:32" says 14:32, not the browser's conversion of it) —
 * the same sentence the model was given. Comparisons against "today/this year"
 * use the browser's clock, which on this app's deployment is the machine that
 * wrote the line.
 */
export function formatChatTime(stamp: ChatStamp, now: number): string {
  const clock = new Date(now);
  const hh = String(stamp.hour).padStart(2, "0");
  const mm = String(stamp.minute).padStart(2, "0");
  const time = `${hh}:${mm}`;
  const sameYear = stamp.year === clock.getFullYear();
  const sameMonth = sameYear && stamp.month === clock.getMonth() + 1;
  const sameDay = sameMonth && stamp.day === clock.getDate();
  if (sameDay) return `today ${time}`;
  const dd = String(stamp.day).padStart(2, "0");
  const mo = String(stamp.month).padStart(2, "0");
  if (sameYear) return `${mo}-${dd} ${time}`;
  return `${stamp.year}-${mo}-${dd} ${time}`;
}

/** Two adjacent user messages this close apart share one timestamp; the later
 *  row says nothing new ("不超过5分钟" — exactly five minutes is still close). */
export const CHAT_TIME_GAP_MS = 5 * MINUTE_MS;
