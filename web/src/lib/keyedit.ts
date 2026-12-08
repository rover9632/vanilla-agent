/**
 * Enter-to-send, composition-aware (docs/plan.md §9 T8.5 跟进).
 *
 * The composer sends on Enter, and an Enter pressed *inside an unfinished IME composition*
 * is not a send — it is the key that commits the candidate the user was choosing. A CJK user
 * typing pinyin therefore loses the whole phrase to a half-typed message unless the handler
 * asks the question this module answers.
 *
 * Three witnesses, and the module trusts any one of them, because browsers disagree about
 * which they provide:
 *
 * - **`isComposing`** (the `KeyboardEvent` property) — the spec's answer, set on the keydown
 *   that ends a composition in Chrome, Firefox and Safari.
 * - **`keyCode === 229`** — the legacy companion. 229 is "Process": the engine is handling
 *   the keystroke, not delivering a character. Some engines that do not maintain
 *   `isComposing` still report it.
 * - **the component's own `onCompositionStart`/`onCompositionEnd` flags** — for the ordering
 *   cases neither field covers: a keystroke that fires keydown *before* `compositionend`
 *   (so the event still says "composing") is caught by the first two, while a browser that
 *   never sets either on the commit keydown is caught by the flag, which only clears when the
 *   engine says the composition ended (or on blur, so a stuck flag cannot disable sending).
 *
 * Kept as a data-in/data-out function rather than inlined in the `textarea`'s handler
 * because the interesting cases are event shapes, not DOM ones — so they are testable in the
 * node environment this repo's vitest uses instead of needing a jsdom keystroke.
 */

/** "Process": the engine consumed the keystroke (an IME in composition). */
export const COMPOSING_KEY_CODE = 229;

/** The part of a keydown event this decision reads. A structural type so a test can hand it
 *  a plain object — and so the component's `event.keyCode` deprecation stays in one place. */
export interface EnterKey {
  key: string;
  shiftKey: boolean;
  isComposing?: boolean;
  keyCode?: number;
}

/**
 * Should this keydown send the composer's text?
 *
 * `composing` is the component's tracked flag; `event` the key's own report. Anything that is
 * not Enter never sends, and Shift+Enter is always a newline (the existing contract, spelled
 * in the composer's hint line). Other modifiers are deliberately not special-cased: Ctrl+Enter
 * has always sent here and this fix is about composition, not about inventing chord bindings.
 */
export function submitsOnEnter(event: EnterKey, composing: boolean): boolean {
  if (event.key !== "Enter") return false;
  if (event.shiftKey) return false;
  if (composing) return false;
  if (event.isComposing === true) return false;
  return event.keyCode !== COMPOSING_KEY_CODE;
}
