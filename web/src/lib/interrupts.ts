/**
 * Pending waits → cards, and the queue store's transitions (docs/plan.md §9 T8.5).
 *
 * The pure layer of the approval UI, in the same split as `reduce.ts` (events → state)
 * and `transcript.ts` (rows + state → cards): every rule that the UI must not get wrong
 * lives here, where it is testable without a DOM. `lib/useInterrupts.ts` is the only
 * thing that fetches, and `components/ApprovalCard.tsx` is only markup over a
 * `PendingCard`.
 *
 * Four rules decide the shape of this file:
 *
 * 1. **The queue is a fetch, not a count of events.** T8.1's boot sweep expires stale
 *    waits *silently* (no `interrupt.resolved` frame is written for a wait nobody was
 *    watching), so a badge derived from the stream would be able to lie forever. The
 *    SSE frames are a **trigger** to re-read `GET /interrupts?status=pending`; the page
 *    is the truth (`mergePage` replaces, it does not union).
 * 2. **Nothing is reconstructed from a payload we did not declare.** `Interrupt.prompt`
 *    is `Record<string, unknown>` on the wire, so each kind is narrowed field by field
 *    below and the renderer sees a `PendingCard`, never the blob. That is §13-D6 made
 *    structural: a `rule_source`, a file name, a line number or a YAML fragment added
 *    server-side *cannot* reach the markup through this layer, because there is no key
 *    in `PendingCard` that could hold it. The card also carries no copy affordance and
 *    no "edit your config" path — the three outcomes (once / session / decline) are the
 *    whole user-facing vocabulary.
 * 3. **An unreadable prompt is said, not guessed.** A row written by an older build (or
 *    hand-inserted) yields an `unreadable` card whose buttons are absent: approving
 *    something you cannot read is worse than letting it time out.
 * 4. **A thread's cards are the user-wide page, intersected by run id.** §7 has no
 *    thread filter on `/interrupts`, and a run belongs to exactly one thread, so
 *    `knownRunIds` + `pendingFor` is the exact join — no new endpoint, no heuristic
 *    matching of a card to a thread.
 */

import type { RunUi, ToolCallUi } from "@/lib/reduce";
import type {
  Interrupt,
  InterruptPage,
  MessageView,
  ResolveBody,
  ResolveResponse,
} from "@/types/generated/api";

/** The approval scopes §7 accepts (`hitl/prompts.py::PermissionScope`). */
export type ScopeChoice = "once" | "session";

/**
 * What the permission card offers. The label wording lives here rather than in the
 * component because the *store* keys on it: `sending[id]` is one of these tokens, and a
 * test asserts which button is disabled while a request is in flight.
 *
 * `dismiss` is deliberately absent: ✕ is not an answer (it leaves the row `pending` and
 * the badge counting it), so it never enters the in-flight map.
 */
export type PermissionChoice = "once" | "session" | "deny";

/** The plan card's choices: approve into a mode, or stay put. */
export type PlanChoice = { decision: "allow" | "deny"; mode: string | null };

// — the narrowed card —————————————————————————————————————————————————————————

export interface PermissionCard {
  kind: "permission";
  /** `interrupt.type`, kept on every card so a renderer can label the row it came from. */
  type: Interrupt["type"];
  tool: string;
  /** The tool's declared kind (`read` / `write` / `exec` / `network` / …), which is the
   *  card's whole risk vocabulary: it is what the mode matrix adjudicates on, and the
   *  engine already names it in `reason`. */
  toolKind: string;
  /** The permission principal as the engine phrased it: a command string, a path, a
   *  host. `null` means the tool declares no target, which is also why `scopes` then
   *  holds only `once` (`hitl/prompts.py` derives the two together). */
  target: string | null;
  /** The mode this run was promised. A name only — the card never renders a rule source. */
  mode: string;
  /** The engine's own sentence: mechanism + rule note + pattern. It is the only prose
   *  on the card, and it is authored server-side (§13-D6). */
  reason: string;
  /** What a `session` approval would be remembered as. Shown verbatim next to that
   *  button, because "remember `bash(git *)`" is a different promise than "remember
   *  this", and the user is the one making it. */
  grantPattern: string | null;
  scopes: ScopeChoice[];
}

export interface QuestionOption {
  label: string;
  description: string | null;
}

export interface QuestionViewItem {
  question: string;
  header: string | null;
  options: QuestionOption[];
  multiSelect: boolean;
  allowOther: boolean;
}

export interface QuestionCard {
  kind: "question";
  type: Interrupt["type"];
  questions: QuestionViewItem[];
}

export interface PlanCard {
  kind: "plan";
  type: Interrupt["type"];
  tool: string;
  /** The mode being left. The card says "out of plan" rather than naming a destination
   *  the user did not choose. */
  fromMode: string;
  /** The destinations on offer, most conservative first, from *this row* — a card can
   *  only offer what the server offered, and an answer naming anything else is a 400. */
  modes: string[];
  plan: string;
  reason: string;
}

/** One renderable input of an MCP form elicitation (T11.4). Field-by-field narrowed;
 *  an `opaque` type is a shape the server asked for that this build refuses to edit —
 *  the card says so and accept stays off. */
export interface ElicitationFieldView {
  name: string;
  label: string;
  type:
    | "string"
    | "number"
    | "integer"
    | "boolean"
    | "enum"
    | "enum-multi"
    | "opaque";
  required: boolean;
  options: string[];
  minimum: number | null;
  maximum: number | null;
}

/** A mid-call question from an MCP server (T11.4): form mode renders inputs, url mode
 *  renders a consent link. `server` is the roster name — the only MCP identity a card
 *  may carry (§7's redaction: no argv, no env, no url besides the one validated field). */
export interface ElicitationCard {
  kind: "elicitation";
  type: Interrupt["type"];
  server: string;
  mode: "form" | "url";
  message: string;
  fields: ElicitationFieldView[];
  url: string | null;
}

/** A row this build cannot render an answer for: a kind with no channel wired, or a
 *  prompt that does not parse. */
export interface UnreadableCard {
  kind: "unreadable";
  type: Interrupt["type"];
  /** Why there are no buttons, in the user's language. Never empty. */
  detail: string;
}

export type CardView =
  PermissionCard | QuestionCard | PlanCard | ElicitationCard | UnreadableCard;

/** One pending row plus its narrowed card — what the tray renders. */
export interface PendingCard {
  interrupt: Interrupt;
  card: CardView;
}

/** The store keeps **raw wire rows** (a page lands as `Interrupt[]`, and `pendingFor`
 *  narrows them on read), so every transition is a plain `Record` splice with no prompt
 *  parsing inside it. `CardKind` is what a transition needs when it wants to say something
 *  about the *kind* of the wait — the row's `type`, narrowed to the kinds this build can
 *  answer, is enough to pick the sentence without re-reading the prompt. */
export type CardKind = Interrupt["type"];

// — narrowing: field by field, never a spread ——————————————————————————————————

type Dict = Record<string, unknown>;

function dict(value: unknown): Dict | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Dict)
    : null;
}

function str(source: Dict, key: string): string | null {
  const value = source[key];
  return typeof value === "string" ? value : null;
}

function nullableStr(source: Dict, key: string): string | null {
  const value = source[key];
  if (value === undefined || value === null) return null;
  return typeof value === "string" ? value : null;
}

function bool(source: Dict, key: string, fallback: boolean): boolean {
  const value = source[key];
  return typeof value === "boolean" ? value : fallback;
}

function strArray(source: Dict, key: string): string[] {
  const value = source[key];
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
}

const UNREADABLE = "this request is not in a shape this build can read";
const UNSUPPORTED =
  "this kind of request cannot be answered from the chat yet — it stays pending until " +
  "its own deadline";

/** `scopes` narrowed, defensively: an unknown value is dropped rather than rendered as a
 *  button the server would refuse. */
function narrowScopes(source: Dict): ScopeChoice[] {
  return strArray(source, "scopes").filter(
    (scope): scope is ScopeChoice => scope === "once" || scope === "session",
  );
}

function permissionCard(prompt: Dict): CardView {
  const tool = str(prompt, "tool");
  const reason = str(prompt, "reason");
  const mode = str(prompt, "mode");
  const toolKind = str(prompt, "kind");
  // `target` is legitimately nullable (a tool that declares no permission principal); the
  // four above are not, so a missing one means the row is not a permission prompt this build
  // was written against.
  if (tool === null || reason === null || mode === null || toolKind === null) {
    return { kind: "unreadable", type: "permission", detail: UNREADABLE };
  }
  return {
    kind: "permission",
    type: "permission",
    tool,
    toolKind,
    target: nullableStr(prompt, "target"),
    mode,
    reason,
    grantPattern: nullableStr(prompt, "grant_pattern"),
    // An absent or foreign `scopes` list is still a readable prompt: `once` is the one
    // outcome §13-D6 guarantees exists, and it is the only one offered then.
    scopes: narrowScopes(prompt).length > 0 ? narrowScopes(prompt) : ["once"],
  };
}

function questionCard(prompt: Dict): CardView {
  const raw = prompt["questions"];
  if (!Array.isArray(raw) || raw.length === 0) {
    return { kind: "unreadable", type: "question", detail: UNREADABLE };
  }
  const questions: QuestionViewItem[] = [];
  for (const entry of raw) {
    const item = dict(entry);
    const text = item === null ? null : str(item, "question");
    if (item === null || text === null) {
      // One malformed question invalidates the whole prompt: answering the readable
      // subset would be answering a question the model never asked.
      return { kind: "unreadable", type: "question", detail: UNREADABLE };
    }
    const rawOptions = Array.isArray(item["options"]) ? item["options"] : [];
    const options: QuestionOption[] = [];
    for (const entry of rawOptions) {
      const option = dict(entry);
      const label = option === null ? null : str(option, "label");
      if (option === null || label === null) continue;
      options.push({ label, description: nullableStr(option, "description") });
    }
    if (options.length === 0) {
      return { kind: "unreadable", type: "question", detail: UNREADABLE };
    }
    questions.push({
      question: text,
      header: nullableStr(item, "header"),
      options,
      multiSelect: bool(item, "multi_select", false),
      allowOther: bool(item, "allow_other", true),
    });
  }
  return { kind: "question", type: "question", questions };
}

function planCard(prompt: Dict): CardView {
  const plan = str(prompt, "plan");
  const tool = str(prompt, "tool");
  const fromMode = str(prompt, "from_mode");
  const reason = str(prompt, "reason");
  const modes = strArray(prompt, "modes");
  if (
    plan === null ||
    tool === null ||
    fromMode === null ||
    reason === null ||
    modes.length === 0
  ) {
    return { kind: "unreadable", type: "plan_approval", detail: UNREADABLE };
  }
  return {
    kind: "plan",
    type: "plan_approval",
    tool,
    fromMode,
    modes,
    plan,
    reason,
  };
}

const ELICITATION_FIELD_TYPES = new Set<ElicitationFieldView["type"]>([
  "string",
  "number",
  "integer",
  "boolean",
  "enum",
  "enum-multi",
  "opaque",
]);

function num(source: Dict, key: string): number | null {
  const value = source[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function elicitationFields(value: unknown): ElicitationFieldView[] | null {
  if (!Array.isArray(value)) return null;
  const fields: ElicitationFieldView[] = [];
  for (const raw of value) {
    const field = dict(raw);
    if (field === null) return null;
    const name = str(field, "name");
    const type = str(field, "type");
    if (
      name === null ||
      type === null ||
      !ELICITATION_FIELD_TYPES.has(type as ElicitationFieldView["type"])
    ) {
      return null;
    }
    fields.push({
      name,
      label: str(field, "label") ?? name,
      type: type as ElicitationFieldView["type"],
      required: bool(field, "required", false),
      options: strArray(field, "options"),
      minimum: num(field, "minimum"),
      maximum: num(field, "maximum"),
    });
  }
  return fields;
}

function elicitationCard(prompt: Dict): CardView {
  const server = str(prompt, "server");
  const mode = str(prompt, "mode");
  const message = str(prompt, "message");
  if (server === null || message === null) {
    return { kind: "unreadable", type: "elicitation", detail: UNREADABLE };
  }
  if (mode === "url") {
    const url = nullableStr(prompt, "url");
    if (url === null) {
      return { kind: "unreadable", type: "elicitation", detail: UNREADABLE };
    }
    return {
      kind: "elicitation",
      type: "elicitation",
      server,
      mode: "url",
      message,
      fields: [],
      url,
    };
  }
  if (mode !== "form") {
    return { kind: "unreadable", type: "elicitation", detail: UNREADABLE };
  }
  const fields = elicitationFields(prompt["fields"]);
  if (fields === null) {
    return { kind: "unreadable", type: "elicitation", detail: UNREADABLE };
  }
  return {
    kind: "elicitation",
    type: "elicitation",
    server,
    mode: "form",
    message,
    fields,
    url: null,
  };
}

/**
 * The row's prompt as a card. The **row's own `type`** decides the reader, never the
 * payload's shape — the same discipline as `app/hitl/answers.py` on the server, and for
 * the same reason: a permission-shaped body posted to a question row must not become a
 * protocol.
 */
export function cardFor(interrupt: Interrupt): CardView {
  const prompt = dict(interrupt.prompt);
  if (prompt === null) {
    return { kind: "unreadable", type: interrupt.type, detail: UNREADABLE };
  }
  switch (interrupt.type) {
    case "permission":
      return permissionCard(prompt);
    case "question":
      return questionCard(prompt);
    case "plan_approval":
      return planCard(prompt);
    case "elicitation":
      return elicitationCard(prompt);
    default:
      return { kind: "unreadable", type: interrupt.type, detail: UNSUPPORTED };
  }
}

// — the request bodies ——————————————————————————————————————————————————————————

/**
 * One §7 body, one spelling per fact.
 *
 * The scope goes in §7's `scope` field and **not** also in `response`: the server accepts
 * either and refuses a request that says two different things (`_validate_answer`), so
 * writing the same fact twice would only create a way for the two to disagree. A denial
 * carries no scope at all — "decline" has nothing to remember.
 */
export function permissionBody(choice: PermissionChoice): ResolveBody {
  if (choice === "deny") return { response: { decision: "deny" } };
  return { response: { decision: "allow" }, scope: choice };
}

/** One question's answer: chosen labels, plus the free-text field when the row offered it. */
export interface QuestionAnswerItem {
  index: number;
  selected: string[];
  other: string | null;
}

/**
 * `POST /resolve` for a question.
 *
 * Every question is answered, in the prompt's own order: `hitl/questions.py` rejects an
 * answer that omits one ("answer every question, or answer it empty to decline"), and an
 * empty selection set is that "empty" — it reaches the model as `(no answer)`, which
 * `builtin/ask.py`'s `render_answers` deliberately distinguishes from agreement.
 *
 * Labels are sent as the row spelled them, and free text is capped to the server's
 * `ANSWER_OTHER_MAX_CHARS` by the server, not silently here: a client that truncated on
 * its own would be editing what the human wrote.
 */
export function questionBody(items: QuestionAnswerItem[]): ResolveBody {
  return {
    response: {
      answers: items.map((item) => ({
        index: item.index,
        ...(item.selected.length > 0 ? { selected: item.selected } : {}),
        ...(item.other !== null && item.other.trim() !== ""
          ? { other: item.other.trim() }
          : {}),
      })),
    },
  };
}

/** `POST /resolve` for a plan approval. Denying omits the mode: nothing is switched. */
export function planBody(choice: PlanChoice): ResolveBody {
  return {
    response:
      choice.decision === "deny" || choice.mode === null
        ? { decision: choice.decision }
        : { decision: choice.decision, mode: choice.mode },
  };
}

/** `POST /resolve` for an elicitation (T11.4). `accept` on a form carries the content;
 *  every other action carries nothing — the server reads `cancel`/`decline` as "the
 *  human did not supply values", and a content dict next to them would be a claim the
 *  user never made. */
export type ElicitationAction = "accept" | "decline" | "cancel";

export function elicitationBody(
  action: ElicitationAction,
  content?: Record<string, string | number | boolean | string[]>,
): ResolveBody {
  if (action !== "accept" || content === undefined) {
    return { response: { action } };
  }
  return { response: { action, content } };
}

// — the queue store ——————————————————————————————————————————————————————————————

/** A rejection, already stripped to the three fields the classification reads (so this
 *  module does not import the transport layer, and a test does not need a fetch). */
export interface Rejection {
  status: number;
  code: string;
  message: string;
}

export interface Outcome {
  id: string;
  runId: string;
  /** Full sentence, ready to render: the store's word for "what your answer did". */
  sentence: string;
}

/**
 * The pending queue, as this tab last read it.
 *
 * Kept in one value so every transition is a pure function a test can drive: a card UI
 * that reads `useState` directly cannot show the difference between "the queue is empty"
 * and "the queue was never read", and that difference is the whole reason `loaded`
 * exists.
 */
export interface QueueState {
  /** Pending rows by id. `mergePage` replaces this; nothing else adds to it. */
  pending: Record<string, Interrupt>;
  /** id → the choice token in flight, so exactly one button per card goes quiet. */
  sending: Record<string, string>;
  /** id → a per-card failure sentence (the queue itself stayed readable). */
  errors: Record<string, string>;
  /** ids hidden with ✕. Still counted by the badge: hiding a wait does not answer it. */
  hidden: Record<string, true>;
  /** Recent answers this tab delivered, oldest first, capped by `OUTCOME_LIMIT`. */
  outcomes: Outcome[];
  /** The last page was full: "there may be more" (`truncated` is not a count). */
  truncated: boolean;
  /** A queue-wide read failed. Shown with a retry, never as an empty tray. */
  error: string | null;
  /** At least one page has landed. `false` distinguishes "nothing is waiting" from
   *  "I do not know yet". */
  loaded: boolean;
}

/** How many outcome sentences a tray remembers. */
export const OUTCOME_LIMIT = 3;

export function emptyQueue(): QueueState {
  return {
    pending: {},
    sending: {},
    errors: {},
    hidden: {},
    outcomes: [],
    truncated: false,
    error: null,
    loaded: false,
  };
}

function without<T>(record: Record<string, T>, key: string): Record<string, T> {
  if (!(key in record)) return record;
  const next = { ...record };
  delete next[key];
  return next;
}

function pushOutcome(outcomes: Outcome[], outcome: Outcome): Outcome[] {
  const next = [
    ...outcomes.filter((entry) => entry.id !== outcome.id),
    outcome,
  ];
  return next.length > OUTCOME_LIMIT
    ? next.slice(next.length - OUTCOME_LIMIT)
    : next;
}

/**
 * A page landed: the queue **is** this page now.
 *
 * A row that left the page left the store, including its in-flight flag and its error:
 * `resolveDelivered`/`resolveRejected` still land afterwards and are no-ops on the row,
 * so a slow page cannot resurrect an answered card. Outcome sentences survive, because
 * the refetch that follows a resolve would otherwise erase the very message that explains
 * why the card vanished.
 */
export function mergePage(state: QueueState, page: InterruptPage): QueueState {
  const pending: Record<string, Interrupt> = {};
  for (const row of page.interrupts) {
    if (row.status !== "pending") continue;
    pending[row.id] = row;
  }
  const sending: Record<string, string> = {};
  for (const [id, choice] of Object.entries(state.sending)) {
    if (id in pending) sending[id] = choice;
  }
  const errors: Record<string, string> = {};
  for (const [id, message] of Object.entries(state.errors)) {
    if (id in pending) errors[id] = message;
  }
  // `hidden` is pruned too, and that is the whole reason it is a keyed record rather than
  // a `Set` of ids the user dismissed once: a ✕ on a row that has since been answered must
  // not survive to silence a *future* row, and ids are not reused, so pruning on read is
  // what keeps this map bounded without a timer.
  const hidden: Record<string, true> = {};
  for (const id of Object.keys(state.hidden)) {
    if (id in pending) hidden[id] = true;
  }
  return {
    ...state,
    pending,
    sending,
    errors,
    hidden,
    truncated: page.truncated,
    error: null,
    loaded: true,
  };
}

/** A queue-wide read failed: keep what is on screen (it is still true as of the read) and
 *  say that the view may be stale. */
export function mergeFailure(state: QueueState, message: string): QueueState {
  return { ...state, error: message };
}

export function beginResolve(
  state: QueueState,
  id: string,
  choice: string,
): QueueState {
  return {
    ...state,
    sending: { ...state.sending, [id]: choice },
    errors: without(state.errors, id),
  };
}

/** The answer landed. The row is settled — the server's copy is the one we render the
 *  outcome from, and keeping a resolved row pending would leave a dead card up. */
export function resolveDelivered(
  state: QueueState,
  id: string,
  response: ResolveResponse,
): QueueState {
  return {
    ...state,
    pending: without(state.pending, id),
    sending: without(state.sending, id),
    errors: without(state.errors, id),
    outcomes: pushOutcome(state.outcomes, {
      id,
      runId: response.interrupt.run_id,
      sentence: deliveredSentence(response),
    }),
  };
}

/**
 * The answer did not land.
 *
 * A 409/404 is not a failure to report — it is the queue having moved (expired, cancelled,
 * answered elsewhere, or gone with its run), so the row leaves the store and the outcome
 * line says what happened. Everything else keeps the card and its buttons: a refused
 * answer is still an answer the user may want to fix and resend.
 */
export function resolveRejected(
  state: QueueState,
  id: string,
  runId: string,
  rejection: Rejection,
): QueueState {
  const { message, gone, session } = classifyRejection(rejection);
  const sending = without(state.sending, id);
  if (gone) {
    return {
      ...state,
      pending: without(state.pending, id),
      sending,
      errors: without(state.errors, id),
      outcomes: pushOutcome(state.outcomes, {
        id,
        runId,
        sentence: `${message} — your answer was not recorded`,
      }),
    };
  }
  if (session !== null) return { ...state, sending, error: session };
  return { ...state, sending, errors: { ...state.errors, [id]: message } };
}

/** ✕ — hide one card **without answering it**. Nothing is posted, the row stays pending, the
 *  badge keeps counting it, and its deadline keeps running: a person scrolling the transcript
 *  to read the context is not making a decision. */
export function dismissCard(state: QueueState, id: string): QueueState {
  return { ...state, hidden: { ...state.hidden, [id]: true } };
}

/** Bring one hidden card back. */
export function restoreCard(state: QueueState, id: string): QueueState {
  return { ...state, hidden: without(state.hidden, id) };
}

/** ✕ hides a card; this un-hides every one of them (the tray's "show N hidden" chip).
 *  Clearing the map wholesale is safe: a flag for a row that is no longer pending has
 *  nothing to hide, and `mergePage` prunes on read anyway. */
export function restoreCards(state: QueueState): QueueState {
  return Object.keys(state.hidden).length === 0
    ? state
    : { ...state, hidden: {} };
}

/**
 * What an unanswered deadline means, per kind — the row's `type` is enough to say it, which
 * is why the store never parses a prompt to build its own sentences.
 *
 * The three differ in what happens next, and the user should learn which: an unanswered
 * approval leaves the call un-executed, an unanswered question reaches the model as
 * "(no answer)", and an unanswered plan approval leaves the thread in the mode it was in.
 */
export function expiredSentence(kind: CardKind): string {
  switch (kind) {
    case "permission":
      return "the approval expired — the call was not run";
    case "question":
      return "the question expired — the model was told nobody answered";
    case "plan_approval":
      return "the plan approval expired — the thread stays in the mode it was in";
    default:
      return "nobody answered in time — the wait expired";
  }
}

/**
 * A deadline passed while we were looking at it.
 *
 * The service expires a wait when its own timer fires, and the boot sweep expires
 * silently — so between that and this tab's refetch, a row can *look* pending with its
 * deadline behind it. Dropping it locally is honest (the deadline is the row's own
 * field) and it is what stops a countdown reading "-3:12".
 */
export function expireOverdue(state: QueueState, ids: string[]): QueueState {
  if (ids.length === 0) return state;
  let next = state;
  for (const id of ids) {
    const row = next.pending[id];
    if (row === undefined) continue;
    next = {
      ...next,
      pending: without(next.pending, id),
      sending: without(next.sending, id),
      errors: without(next.errors, id),
      outcomes: pushOutcome(next.outcomes, {
        id,
        runId: row.run_id,
        sentence: expiredSentence(row.type),
      }),
    };
  }
  return next;
}

/** Outcomes belong to runs, and the tray shows the ones for the thread on screen. */
export function outcomesFor(state: QueueState, runIds: Set<string>): Outcome[] {
  return state.outcomes.filter((outcome) => runIds.has(outcome.runId));
}

/** Remove an outcome line once the user has acknowledged it. */
export function clearOutcome(state: QueueState, id: string): QueueState {
  const outcomes = state.outcomes.filter((entry) => entry.id !== id);
  return outcomes.length === state.outcomes.length
    ? state
    : { ...state, outcomes };
}

// — reads the components make ————————————————————————————————————————————————————

/** Oldest first: the order the agent asked, which is the order answering them makes sense. */
export function sortedPending(rows: Record<string, Interrupt>): Interrupt[] {
  return Object.values(rows).sort((a, b) => {
    const byCreated = Date.parse(a.created_at) - Date.parse(b.created_at);
    return byCreated !== 0 ? byCreated : a.id.localeCompare(b.id);
  });
}

/** The runs the queue is parked on, for a per-thread marker (`ThreadView.last_run_id`
 * matches one of these). A set, because the answer is a membership test and a run can hold
 * several waits (a batch of questions, or an approval that expired unanswered). */
export function waitingRunIds(state: QueueState): Set<string> {
  return new Set(Object.values(state.pending).map((row) => row.run_id));
}

/**
 * The run ids this thread owns, from everything the panel already holds.
 *
 * Three sources, all of them exact: history rows carry `run_id`, the live fold is keyed
 * by run id, and the thread detail's `active_run` names the one a reload must reattach
 * to. A parked run is in all three, and a thread has at most one active run (§7), so
 * this is a set membership test and never a guess.
 */
export function knownRunIds(
  messages: MessageView[],
  runs: RunUi[],
  activeRunId: string | null,
): Set<string> {
  const ids = new Set<string>();
  for (const message of messages) {
    if (message.run_id !== null) ids.add(message.run_id);
  }
  for (const run of runs) ids.add(run.runId);
  if (activeRunId !== null) ids.add(activeRunId);
  return ids;
}

/** The thread's cards: pending, on this thread's runs, not hidden by ✕. */
export function pendingFor(
  state: QueueState,
  runIds: Set<string>,
): PendingCard[] {
  return sortedPending(state.pending)
    .filter((row) => runIds.has(row.run_id) && !(row.id in state.hidden))
    .map((row) => ({ interrupt: row, card: cardFor(row) }));
}

/** Rows this thread holds back with ✕ — the chip that undoes it. */
export function hiddenCount(state: QueueState, runIds: Set<string>): number {
  return Object.values(state.pending).filter(
    (row) => runIds.has(row.run_id) && row.id in state.hidden,
  ).length;
}

/** What the badge says. `truncated` is the server's "there may be more", not a count. */
export interface Badge {
  count: number;
  truncated: boolean;
  /** False until the first page lands: "no waits" must not be shown as a fact then. */
  known: boolean;
}

export function badge(state: QueueState): Badge {
  return {
    count: Object.keys(state.pending).length,
    truncated: state.truncated,
    known: state.loaded,
  };
}

/**
 * The whole call, from the transcript's own fold — the answer to T8.2's open question
 * ("the card must be able to show the call, not only the summary target").
 *
 * No new endpoint: `tool_call.args_delta` frames already carry the argument JSON as text,
 * live and on replay, and `transcript.ts` keeps it on the card. The join key is the one
 * thing the wire does *not* give us (`interrupt.tool_call_id` is the DB row id, while the
 * card knows the provider's `call_id`), so this matches on **name among the calls that
 * have not finished** — a permission wait parks its call before the handler runs, so the
 * parked card is exactly the one still `streaming`.
 *
 * Ambiguity returns `null` rather than a coin flip. Two parallel `bash` calls both parked
 * would make a wrong pairing possible, and printing a different call's arguments under an
 * "allow" button is the one mistake this card must not make.
 */
export function parkedCall(
  runs: RunUi[],
  name: string,
): { args: string; callId: string | null } | null {
  const candidates: ToolCallUi[] = [];
  for (const run of runs) {
    for (const bubble of run.bubbles) {
      for (const call of bubble.toolCalls) {
        if (call.name === name && call.status === "streaming") {
          candidates.push(call);
        }
      }
    }
  }
  if (candidates.length !== 1) return null;
  const call = candidates[0];
  if (call.args.trim() === "") return null;
  return { args: call.args, callId: call.callId };
}

// — deadlines ——————————————————————————————————————————————————————————————————————

/** `timeout_at - now`, in ms. `null` when the row's timestamp is unreadable, which the
 *  renderer treats as "no countdown" rather than as an expired wait. */
export function remainingMs(timeoutAt: string, now: number): number | null {
  const at = Date.parse(timeoutAt);
  if (Number.isNaN(at) || Number.isNaN(now)) return null;
  return at - now;
}

export function isOverdue(timeoutAt: string, now: number): boolean {
  const remaining = remainingMs(timeoutAt, now);
  return remaining !== null && remaining <= 0;
}

/** `expires in 4m 12s` / `expires in 1h 03m` / `expired`. Injected clock, same rule as
 *  `lib/time.ts`: the wording is ours to pin in a test. */
export function deadlineLabel(timeoutAt: string, now: number): string {
  const remaining = remainingMs(timeoutAt, now);
  if (remaining === null) return "waiting for an answer";
  if (remaining <= 0) return "expired";
  const total = Math.floor(remaining / 1000);
  if (total < 60) return `expires in ${total}s`;
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (hours > 0)
    return `expires in ${hours}h ${String(minutes).padStart(2, "0")}m`;
  const seconds = total % 60;
  return `expires in ${minutes}m ${String(seconds).padStart(2, "0")}s`;
}

// — what an answer did —————————————————————————————————————————————————————————————

/**
 * `ResolveResponse` in the user's language.
 *
 * The three `delivered` values are three different facts (T8.2's hand-off), and the
 * endpoint reports which one happened rather than making them agree — so the card must
 * not over-promise. `waiter` is "it is running"; `resumed` is "it is running, after a
 * restart, and N parked calls went back out"; `recorded` is "your decision is durable and
 * nothing was continued", which needs `resume_reason` to be legible at all.
 */
export function deliveredSentence(response: ResolveResponse): string {
  const { delivered, resume_reason: reason, resumed_calls: calls } = response;
  if (delivered === "waiter") return "answered — the run is continuing";
  if (delivered === "resumed") {
    return calls > 0
      ? `answered — the run was restarted and ${calls} parked call${calls === 1 ? "" : "s"} resumed`
      : "answered — the run was restarted";
  }
  const why = resumeReasonSentence(reason);
  return why === null
    ? "answered — your decision is recorded"
    : `recorded — ${why}`;
}

/** `RunAssembler.resume`'s reasons, each of which is a fact about the *run*, not a fault. */
export function resumeReasonSentence(reason: string | null): string | null {
  if (reason === null) return null;
  switch (reason) {
    case "live":
      return "the run is already running here, so nothing needed restarting";
    case "thread_archived":
      return "the thread is archived, so the run will not continue";
    case "model_changed":
      return "this thread's model changed since the run started, so it was not resumed";
    case "tools_unwired":
      return "this build has no tool runner wired, so the call was not replayed";
    case "start_refused":
      return "the service refused to start the run again — your answer is still recorded";
    case "pending":
    case "running":
    case "completed":
    case "failed":
    case "cancelled":
      return `the run is already ${reason}`;
    default:
      // A reason this build has never seen is still worth showing verbatim: the answer's
      // durability is the fact, and the reason is one sentence of colour.
      return `the run was not continued (${reason})`;
  }
}

/**
 * A rejection, classified — the one table `resolveRejected` acts on, so the wording and
 * the state transition cannot drift apart.
 *
 * `gone` means the row is no longer a wait (409: the CAS lost to expiry, cancellation or
 * an answer that arrived first; 404: the row is not the caller's or its run is gone). Both
 * are queue facts, not card faults, so they belong in the outcome line rather than in a
 * red strip on a card the user can no longer answer. `session` is the one failure that is
 * panel-wide rather than card-wide: nothing the user clicks next will work until they sign
 * in again.
 */
export function classifyRejection(rejection: Rejection): {
  message: string;
  gone: boolean;
  session: string | null;
} {
  if (rejection.status === 409) {
    return {
      message: "that wait had already ended",
      gone: true,
      session: null,
    };
  }
  if (rejection.status === 404) {
    return { message: "that request is gone", gone: true, session: null };
  }
  if (rejection.code === "unauthenticated") {
    return {
      message: "your session expired",
      gone: false,
      session: "your session expired — sign in again to answer",
    };
  }
  return {
    // A 400 from `/resolve` names the field or the expected shape (the server's envelope
    // message, which §13-D6 keeps free of configuration identity), so it is worth showing
    // verbatim: it is the difference between "the service refused" and "this row never
    // offered a session scope".
    message: rejection.message || "the service refused this answer",
    gone: false,
    session: null,
  };
}
