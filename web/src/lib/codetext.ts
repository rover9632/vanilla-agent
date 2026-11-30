/**
 * Flattening a rendered subtree to its text (T5.5, for the copy button).
 *
 * Lives apart from `Markdown.tsx` because that is where the test seam has to be: the
 * copy button's payload never appears in static markup (it is read at *click* time), so
 * an assertion about "what gets copied" can only be made against this function — the
 * alternative was a jsdom click test for a twelve-line walker.
 *
 * react-markdown hands the `pre` override its own element tree (`<code>` with string or
 * array children — and syntax-highlighting plugins, if one ever lands here, nest spans).
 * Strings and numbers concatenate; elements recurse through `props.children`; anything
 * else contributes nothing. No `toString` on unknown objects: a `[object Object]` in a
 * copied snippet is worse than the missing character.
 */

export function nodeText(node: unknown): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(nodeText).join("");
  if (
    typeof node === "object" &&
    node !== null &&
    "props" in node &&
    (node as { props: { children?: unknown } }).props
  ) {
    return nodeText((node as { props: { children?: unknown } }).props.children);
  }
  return "";
}

/** The code a copy button hands over: the subtree's text, minus one trailing newline
 *  (fenced blocks always carry it; copied code should not). */
export function copyText(children: unknown): string {
  return nodeText(children).replace(/\n$/, "");
}
