/**
 * Relative times for the thread sidebar (T5.5).
 *
 * Pure and clock-injected rather than `Intl.RelativeTimeFormat`: the sidebar shows
 * "when did this thread last move", the exact wording is ours to pin in a test, and a
 * locale-dependent string would make the render assertion drift with the runtime's
 * language. Dates older than a week fall back to the ISO day — the ordering matters
 * more than the countdown there, and `2026-11-13` sorts in your head.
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
