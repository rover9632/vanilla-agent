"use client";

/**
 * The approval tray (docs/plan.md §9 T8.5): the pending waits this thread owns, docked
 * between the transcript and the composer.
 *
 * Plan §9 names this piece `ApprovalDialog`. It is **not** a modal dialog, and that is a
 * decision rather than a shortcut: the run is parked, and the thing a person does next is
 * read the conversation that led here (the plan text, the file the agent wants to write, the
 * command it wants to run). A scrim over the transcript would make the one act that needs
 * context require closing the card first. So it is a card region that cannot be missed —
 * amber, above the input, with its own countdown — and it carries `role="group"` rather than
 * `role="dialog"`, because nothing here traps focus or closes on Escape.
 *
 * What the card shows, and what it must never show (§13-D6, the boundary T7.6 and T8.2 drew
 * around the engine's prose):
 *
 * - **the three outcomes only** — `once` / `session` / decline for an approval, and no
 *   fourth. No "always", no "edit the rules", no configuration file name, no `file:line`, no
 *   YAML, and no copy affordance for any of it: a permanent change is an operator action on
 *   the shell, and pointing a chat user at it would promise a path the product deliberately
 *   does not offer.
 * - **the remembered pattern**, verbatim, under the `session` button — "this session will
 *   remember `bash(git *)`" is the sentence that turns a session approval into a decision
 *   instead of a click.
 * - **the engine's own `reason`**, which may name the mechanism, the rule's `note`, and the
 *   pattern, because those are what was asked about.
 *
 * The `session` button is offered only when the row both offered the scope **and** carries a
 * pattern: `app/hitl/permission.py` answers "this approval has no expressible session scope"
 * otherwise, and a button whose click is guaranteed to 400 is worse than no button.
 *
 * ✕ dismisses *without answering*: the row stays pending, the badge keeps counting it, and
 * the tray's chip brings it back. A dismiss that quietly denied would be the most expensive
 * misclick in the app.
 */

import { useMemo, useState } from "react";

import { Markdown } from "@/components/Markdown";
import {
  deadlineLabel,
  elicitationBody,
  parkedCall,
  permissionBody,
  planBody,
  questionBody,
  type CardKind,
  type CardView,
  type Outcome,
  type PendingCard,
  type PermissionChoice,
  type QuestionAnswerItem,
} from "@/lib/interrupts";
import type { RunUi } from "@/lib/reduce";
import type { ResolveBody } from "@/types/generated/api";

/** The user-facing name of each `interrupt.type`. These are display labels for the wire
 *  vocabulary, and the only place that vocabulary reaches a person. */
export const KIND_LABEL: Record<CardKind, string> = {
  permission: "approval",
  question: "question",
  plan_approval: "plan approval",
  elicitation: "connector request",
};

/** What the card hands up: an answer body and the token the store keys its in-flight flag
 *  on. The row is already bound, so a card cannot answer a different wait by accident. */
export type AnswerFn = (body: ResolveBody, token: string) => void;

export interface TrayProps {
  cards: PendingCard[];
  sending: Record<string, string>;
  errors: Record<string, string>;
  now: number;
  /** The runs on screen, for the whole-call lookup (`lib/interrupts.ts:parkedCall`). */
  runs: RunUi[];
  /** Runs whose terminal frame already landed: answering still records the decision, but
   *  nothing continues, and the card says so rather than letting the user wait. */
  endedRuns: Set<string>;
  onAnswer: (card: PendingCard, body: ResolveBody, token: string) => void;
  onDismiss: (id: string) => void;
  /** Waits on this thread the user hid with ✕, and the way back. */
  hiddenCount: number;
  onRestoreAll: () => void;
  /** What this tab's answers did, newest last (`lib/interrupts.ts:QueueState.outcomes`).
   *  They outlive the card — the row leaves the queue the moment it is answered, and the
   *  sentence saying *which* kind of "answered" it was (`delivered`) is the part a user needs
   *  after the button disappears — and then fade on their own (`useInterrupts`'
   *  `OUTCOME_TTL_MS`): a receipt is not a transcript. */
  outcomes: Outcome[];
  onAcknowledge: (id: string) => void;
  /** A queue read failed: the tray keeps showing what it had and says it may be stale,
   *  rather than rendering an empty queue (which would be the lie). */
  queueError: string | null;
  onRetry: () => void;
}

export function ApprovalTray({
  cards,
  outcomes,
  queueError,
  hiddenCount,
  onRestoreAll,
  onAcknowledge,
  onRetry,
  ...rest
}: TrayProps) {
  if (
    cards.length === 0 &&
    hiddenCount === 0 &&
    outcomes.length === 0 &&
    queueError === null
  ) {
    return null;
  }
  return (
    <section
      aria-label="waiting for you"
      aria-live="polite"
      className="mx-auto flex w-full max-w-3xl flex-col gap-2 px-4 pb-2"
    >
      {queueError !== null ? (
        <div className="flex items-center justify-between gap-3 rounded-md border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-800">
          <span className="min-w-0 truncate">
            the waiting list may be out of date — {queueError}
          </span>
          <button
            type="button"
            onClick={onRetry}
            className="shrink-0 underline"
          >
            retry
          </button>
        </div>
      ) : null}
      {cards.map((card) => (
        <ApprovalCard key={card.interrupt.id} card={card} {...rest} />
      ))}
      {outcomes.map((outcome) => (
        <div
          key={outcome.id}
          className="flex items-center justify-between gap-3 rounded-md border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs text-stone-600"
        >
          <span className="min-w-0">{outcome.sentence}</span>
          <button
            type="button"
            onClick={() => onAcknowledge(outcome.id)}
            aria-label="dismiss this notice"
            className="shrink-0 text-stone-400 hover:text-stone-600"
          >
            ✕
          </button>
        </div>
      ))}
      {hiddenCount > 0 ? (
        // A dismiss must stay recoverable without a page reload: the row is still waiting,
        // and "I hid it and now I cannot find it" is the failure this chip exists to undo.
        <button
          type="button"
          onClick={onRestoreAll}
          className="self-start text-[11px] text-sky-700 underline"
        >
          {hiddenCount} waiting request{hiddenCount === 1 ? "" : "s"} hidden
        </button>
      ) : null}
    </section>
  );
}

export interface ApprovalCardProps {
  card: PendingCard;
  sending: Record<string, string>;
  errors: Record<string, string>;
  now: number;
  runs: RunUi[];
  endedRuns: Set<string>;
  onAnswer: TrayProps["onAnswer"];
  onDismiss: (id: string) => void;
}

export function ApprovalCard({
  card,
  sending,
  errors,
  now,
  runs,
  endedRuns,
  onAnswer,
  onDismiss,
}: ApprovalCardProps) {
  const { interrupt, card: view } = card;
  const choice = sending[interrupt.id] ?? null;
  const error = errors[interrupt.id];
  const answer: AnswerFn = (body, token) => onAnswer(card, body, token);
  const headline =
    view.kind === "permission" || view.kind === "plan"
      ? view.tool
      : view.kind === "question"
        ? "the agent is asking"
        : view.kind === "elicitation"
          ? `“${view.server}” asks`
          : KIND_LABEL[interrupt.type];

  return (
    <div
      role="group"
      aria-label={`${KIND_LABEL[interrupt.type]} waiting for an answer`}
      className="rounded-md border border-amber-300 border-l-4 border-l-amber-500 bg-amber-50/70 px-3 py-2.5 shadow-sm"
    >
      <div className="flex items-baseline justify-between gap-2 text-sm">
        <span className="flex min-w-0 items-baseline gap-2">
          <span className="shrink-0 rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-amber-800">
            {KIND_LABEL[interrupt.type]}
          </span>
          <span className="truncate font-medium text-stone-800">
            {headline}
          </span>
        </span>
        <span className="flex shrink-0 items-center gap-2 text-[11px] text-stone-500">
          <span>{deadlineLabel(interrupt.timeout_at, now)}</span>
          <button
            type="button"
            onClick={() => onDismiss(interrupt.id)}
            aria-label="hide this card — it stays waiting"
            className="rounded px-1 text-stone-500 hover:bg-amber-100 hover:text-stone-700"
          >
            ✕
          </button>
        </span>
      </div>

      {endedRuns.has(interrupt.run_id) ? (
        <p className="mt-1 text-xs text-stone-500">
          this run has already ended — answering records your decision, and
          nothing will continue
        </p>
      ) : null}

      <CardBody view={view} runs={runs} choice={choice} answer={answer} />

      {error !== undefined ? (
        <p role="alert" className="mt-1.5 text-xs text-red-700">
          {error}
        </p>
      ) : null}
    </div>
  );
}

/** The kind-specific body, so the frame above is written once. */
function CardBody({
  view,
  runs,
  choice,
  answer,
}: {
  view: CardView;
  runs: RunUi[];
  choice: string | null;
  answer: AnswerFn;
}) {
  switch (view.kind) {
    case "permission":
      return (
        <PermissionBody
          view={view}
          runs={runs}
          choice={choice}
          answer={answer}
        />
      );
    case "question":
      return <QuestionBody view={view} choice={choice} answer={answer} />;
    case "plan":
      return <PlanBody view={view} choice={choice} answer={answer} />;
    case "elicitation":
      return <ElicitationBody view={view} choice={choice} answer={answer} />;
    default:
      // No buttons: what the row says about itself is all this card can honestly offer.
      return <p className="mt-1 text-xs text-stone-600">{view.detail}</p>;
  }
}

interface BodyProps<View> {
  view: View;
  /** The choice token in flight for this row (`null` when nothing is). Any in-flight answer
   *  quiets the whole card: two answers for one wait would be settled by the row's CAS, and
   *  the loser deserves a sentence rather than a 409. */
  choice: string | null;
  answer: AnswerFn;
}

// — permission ————————————————————————————————————————————————————————————————————

type PermissionView = Extract<CardView, { kind: "permission" }>;

function PermissionBody({
  view,
  runs,
  choice,
  answer,
}: BodyProps<PermissionView> & { runs: RunUi[] }) {
  // The whole call, from the transcript's own fold: `prompt.target` is the permission
  // principal — a path for a write, a host for a fetch — which is not the payload. The args
  // are *looked up* rather than requested, and the lookup returns `null` when pairing would
  // be a guess (`parkedCall`), so no card ever prints a sibling call's arguments under an
  // "allow" button.
  const call = useMemo(() => parkedCall(runs, view.tool), [runs, view.tool]);
  const offersSession =
    view.scopes.includes("session") && view.grantPattern !== null;
  const send = (choiceToken: PermissionChoice) =>
    void answer(permissionBody(choiceToken), choiceToken);

  return (
    <>
      {view.target !== null ? (
        <pre className="mt-1.5 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded bg-white px-2 py-1.5 font-mono text-[12.5px] leading-relaxed text-stone-800">
          {view.target}
        </pre>
      ) : (
        <p className="mt-1.5 text-xs text-stone-600">
          this tool asks for permission without naming a target, so only this
          one call can be approved
        </p>
      )}

      <p className="mt-1.5 text-xs leading-relaxed text-stone-600">
        {view.reason}
      </p>

      {/* What the call *is* (its risk surface) in the only two words the engine supplies:
          the tool's kind and the mode the run was promised. The rule that fired is
          `reason`'s job, and a config location is nobody's job here. */}
      <p className="mt-1 text-[11px] text-stone-500">
        kind {view.toolKind} · {view.mode} mode
      </p>

      {call !== null ? (
        <details className="mt-1.5 text-xs text-stone-500">
          <summary className="cursor-pointer">
            the whole call, as the model wrote it
          </summary>
          <pre className="mt-1 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded border border-stone-200 bg-stone-100 px-2 py-1.5 font-mono text-[12px] leading-relaxed text-stone-800">
            {call.args}
          </pre>
        </details>
      ) : null}

      <div className="mt-2 flex flex-wrap items-center gap-2">
        <Action
          token="once"
          label="allow once"
          choice={choice}
          tone="primary"
          onSubmit={() => send("once")}
        />
        {offersSession ? (
          <Action
            token="session"
            label="allow for this session"
            choice={choice}
            tone="primary"
            onSubmit={() => send("session")}
          />
        ) : null}
        <Action
          token="deny"
          label="deny"
          choice={choice}
          tone="danger"
          onSubmit={() => send("deny")}
        />
      </div>

      {offersSession && view.grantPattern !== null ? (
        <p className="mt-1 text-[11px] text-stone-500">
          “allow for this session” remembers{" "}
          <code className="rounded bg-stone-200/70 px-1 font-mono text-[11px]">
            {view.grantPattern}
          </code>{" "}
          for this thread, until the service restarts or its configuration is
          reloaded
        </p>
      ) : null}
    </>
  );
}

// — question ————————————————————————————————————————————————————————————————————————

type QuestionView = Extract<CardView, { kind: "question" }>;

function QuestionBody({ view, choice, answer }: BodyProps<QuestionView>) {
  const [selected, setSelected] = useState<Record<number, string[]>>({});
  const [other, setOther] = useState<Record<number, string>>({});
  const busy = choice !== null;

  const toggle = (index: number, label: string, multi: boolean) => {
    setSelected((current) => {
      const have = current[index] ?? [];
      if (!multi) return { ...current, [index]: [label] };
      return {
        ...current,
        [index]: have.includes(label)
          ? have.filter((entry) => entry !== label)
          : [...have, label],
      };
    });
  };

  const items: QuestionAnswerItem[] = view.questions.map((question, index) => ({
    index,
    selected: selected[index] ?? [],
    other: question.allowOther ? (other[index] ?? "") : null,
  }));
  const complete = items.every(
    (item) =>
      item.selected.length > 0 ||
      (item.other !== null && item.other.trim() !== ""),
  );

  /** `skip` sends every question with an empty answer, which is the shape the server reads
   *  as "declined" — not a missing entry, which it refuses as an incomplete answer. */
  const send = (skip: boolean) => {
    const payload: QuestionAnswerItem[] = skip
      ? items.map((item) => ({ index: item.index, selected: [], other: null }))
      : items;
    void answer(questionBody(payload), skip ? "skip" : "send");
  };

  return (
    <>
      <ol className="mt-1.5 flex flex-col gap-2.5">
        {view.questions.map((question, index) => {
          const options = question.options.map((option) => (
            <label
              key={option.label}
              className="flex cursor-pointer items-start gap-2 text-[13px] text-stone-700"
            >
              <input
                type={question.multiSelect ? "checkbox" : "radio"}
                name={`q-${index}`}
                checked={(selected[index] ?? []).includes(option.label)}
                disabled={busy}
                onChange={() =>
                  toggle(index, option.label, question.multiSelect)
                }
                className="mt-0.5"
              />
              <span>
                {option.label}
                {option.description !== null ? (
                  <span className="block text-[11px] text-stone-500">
                    {option.description}
                  </span>
                ) : null}
              </span>
            </label>
          ));
          return (
            <li key={`${index}:${question.question}`}>
              <p className="text-[13px] font-medium text-stone-800">
                {question.header !== null ? (
                  <span className="mr-1.5 rounded bg-stone-200 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-stone-600">
                    {question.header}
                  </span>
                ) : null}
                {question.question}
              </p>
              {question.multiSelect ? (
                <p className="mt-0.5 text-[11px] text-stone-500">
                  pick any that apply
                </p>
              ) : null}
              <div className="mt-1 flex flex-col gap-1">{options}</div>
              {question.allowOther ? (
                <input
                  type="text"
                  value={other[index] ?? ""}
                  disabled={busy}
                  placeholder="or write your own answer"
                  onChange={(event) =>
                    setOther((current) => ({
                      ...current,
                      [index]: event.target.value,
                    }))
                  }
                  className="mt-1.5 w-full rounded border border-stone-300 bg-white px-2 py-1 text-[13px] disabled:bg-stone-100"
                />
              ) : null}
            </li>
          );
        })}
      </ol>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <Action
          token="send"
          label="send answers"
          choice={choice}
          disabled={!complete}
          tone="primary"
          onSubmit={() => send(false)}
        />
        <Action
          token="skip"
          label="no answer"
          choice={choice}
          tone="plain"
          onSubmit={() => send(true)}
        />
      </div>
      <p className="mt-1 text-[11px] text-stone-500">
        “no answer” is sent as an explicit skip — the model is told nobody
        answered, which is not the same as agreeing
      </p>
    </>
  );
}

// — plan approval ————————————————————————————————————————————————————————————————————

type PlanView = Extract<CardView, { kind: "plan" }>;

function PlanBody({ view, choice, answer }: BodyProps<PlanView>) {
  const [mode, setMode] = useState<string>(view.modes[0]);
  // A row that stops offering the picked mode (impossible today: a prompt is immutable) still
  // renders a real radio, because `mode` is what the submit reads.
  const selected = view.modes.includes(mode) ? mode : view.modes[0];
  const busy = choice !== null;

  return (
    <>
      <p className="mt-1.5 text-xs leading-relaxed text-stone-600">
        {view.reason} The thread is in <b>{view.fromMode}</b> mode now;
        approving switches it to <b>{selected}</b>.
      </p>
      <div className="mt-1.5 max-h-64 overflow-auto rounded border border-stone-200 bg-white px-3 py-2">
        <Markdown text={view.plan} />
      </div>
      <fieldset className="mt-2">
        <legend className="text-[11px] font-semibold uppercase tracking-wide text-stone-500">
          switch to
        </legend>
        <div className="mt-1 flex flex-wrap gap-3">
          {view.modes.map((candidate) => (
            <label
              key={candidate}
              className="flex cursor-pointer items-center gap-1.5 text-[13px] text-stone-700"
            >
              <input
                type="radio"
                name="plan-mode"
                value={candidate}
                checked={selected === candidate}
                disabled={busy}
                onChange={() => setMode(candidate)}
              />
              {candidate}
            </label>
          ))}
        </div>
      </fieldset>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <Action
          token={selected}
          label={`approve → ${selected}`}
          choice={choice}
          tone="primary"
          onSubmit={() =>
            void answer(
              planBody({ decision: "allow", mode: selected }),
              selected,
            )
          }
        />
        <Action
          token="deny"
          label="stay as we are"
          choice={choice}
          tone="danger"
          onSubmit={() =>
            void answer(planBody({ decision: "deny", mode: null }), "deny")
          }
        />
      </div>
      <p className="mt-1 text-[11px] text-stone-500">
        the switch lasts for this thread in this service process only — a
        restart or a configuration reload returns it to the mode the thread was
        created with
      </p>
    </>
  );
}

// — elicitation (T11.4) —————————————————————————————————————————————————————————————

type ElicitationView = Extract<CardView, { kind: "elicitation" }>;
type FieldValue = string | number | boolean | string[];

/** The mid-call question an MCP server asked (T11.4). The card is the only place the
 *  server's message is rendered, and it renders as *text*, never as markup — the server
 *  is untrusted input (§8.5); same for the url, which is an <a> the browser validates
 *  on click, and which the server-side flattening already restricted to http(s). */
function ElicitationBody({ view, choice, answer }: BodyProps<ElicitationView>) {
  const [values, setValues] = useState<
    Record<string, string | boolean | string[]>
  >({});
  const busy = choice !== null;

  const textValue = (name: string): string => {
    const raw = values[name];
    return typeof raw === "string" ? raw : "";
  };

  const setField = (name: string, value: string | boolean | string[]) =>
    setValues((current) => ({ ...current, [name]: value }));

  const toggleMulti = (name: string, option: string) =>
    setValues((current) => {
      const have = Array.isArray(current[name])
        ? (current[name] as string[])
        : [];
      return {
        ...current,
        [name]: have.includes(option)
          ? have.filter((entry) => entry !== option)
          : [...have, option],
      };
    });

  /** The content dict `accept` would send, or `undefined` when the typed values do not
   *  parse — the button stays off rather than shipping a 400. */
  const content = (): Record<string, FieldValue> | undefined => {
    if (view.mode === "url") return undefined;
    const out: Record<string, FieldValue> = {};
    for (const field of view.fields) {
      const raw = values[field.name];
      if (field.type === "boolean") {
        out[field.name] = raw === true;
        continue;
      }
      if (field.type === "enum-multi") {
        out[field.name] = Array.isArray(raw) ? raw : [];
        continue;
      }
      const text = typeof raw === "string" ? raw.trim() : "";
      if (text === "") continue; // optional and untouched — omit, don't invent
      if (field.type === "number" || field.type === "integer") {
        const parsedNum = Number(text);
        if (!Number.isFinite(parsedNum)) return undefined;
        if (field.type === "integer" && !Number.isInteger(parsedNum))
          return undefined;
        if (field.minimum !== null && parsedNum < field.minimum)
          return undefined;
        if (field.maximum !== null && parsedNum > field.maximum)
          return undefined;
        out[field.name] = parsedNum;
        continue;
      }
      if (field.type === "enum") {
        if (!field.options.includes(text)) return undefined;
        out[field.name] = text;
        continue;
      }
      out[field.name] = text;
    }
    return out;
  };

  const requiredFilled = view.fields.every((field) => {
    if (!field.required) return true;
    if (field.type === "boolean") return true; // `false` is an answer too
    const raw = values[field.name];
    if (Array.isArray(raw)) return raw.length > 0;
    return typeof raw === "string" && raw.trim() !== "";
  });
  const parsed = content();
  const opaqueRequired = view.fields.some(
    (field) => field.type === "opaque" && field.required,
  );
  const canSubmit =
    !opaqueRequired &&
    requiredFilled &&
    (view.mode === "url" || parsed !== undefined);

  const inputClass =
    "w-full rounded border border-stone-300 bg-white px-2 py-1 text-[13px] text-stone-800 disabled:opacity-50";

  return (
    <>
      <p className="mt-1 text-xs text-stone-600">
        {view.message}{" "}
        <span className="text-stone-400">
          — asked mid-call by “{view.server}”
        </span>
      </p>
      {opaqueRequired ? (
        <p className="mt-1 text-xs text-red-700">
          one required field has a shape this build cannot render — declining is
          the only honest answer
        </p>
      ) : null}
      {view.mode === "url" ? (
        <p className="mt-1.5 text-[13px]">
          <a
            href={view.url ?? "#"}
            target="_blank"
            rel="noreferrer noopener"
            className="text-blue-700 underline break-all"
          >
            {view.url}
          </a>
        </p>
      ) : (
        <div className="mt-1.5 flex flex-col gap-2">
          {view.fields.map((field) => (
            <label
              key={field.name}
              className="flex flex-col gap-0.5 text-[12px] text-stone-600"
            >
              <span>
                {field.label}
                {field.required ? (
                  <span className="text-red-600"> *</span>
                ) : null}
              </span>
              {field.type === "boolean" ? (
                <input
                  type="checkbox"
                  className="w-4"
                  disabled={busy}
                  checked={values[field.name] === true}
                  onChange={(event) =>
                    setField(field.name, event.target.checked)
                  }
                />
              ) : field.type === "enum" ? (
                <select
                  className={inputClass}
                  disabled={busy}
                  value={textValue(field.name)}
                  onChange={(event) => setField(field.name, event.target.value)}
                >
                  <option value="" disabled>
                    choose…
                  </option>
                  {field.options.map((option) => (
                    <option key={option} value={option}>
                      {option}
                    </option>
                  ))}
                </select>
              ) : field.type === "enum-multi" ? (
                <span className="flex flex-col gap-0.5">
                  {field.options.map((option) => (
                    <label
                      key={option}
                      className="flex items-center gap-1.5 text-[13px] text-stone-700"
                    >
                      <input
                        type="checkbox"
                        disabled={busy}
                        checked={(Array.isArray(values[field.name])
                          ? (values[field.name] as string[])
                          : []
                        ).includes(option)}
                        onChange={() => toggleMulti(field.name, option)}
                      />
                      {option}
                    </label>
                  ))}
                </span>
              ) : field.type === "opaque" ? (
                <span className="text-[12px] text-stone-400 italic">
                  (a shape this build cannot edit)
                </span>
              ) : (
                <input
                  type={field.type === "string" ? "text" : "number"}
                  className={inputClass}
                  disabled={busy}
                  value={textValue(field.name)}
                  onChange={(event) => setField(field.name, event.target.value)}
                />
              )}
            </label>
          ))}
        </div>
      )}
      <div className="mt-2 flex gap-2">
        <Action
          token="accept"
          label={view.mode === "url" ? "done, continue" : "submit"}
          choice={choice}
          disabled={!canSubmit}
          tone="primary"
          onSubmit={() =>
            void answer(elicitationBody("accept", content()), "accept")
          }
        />
        <Action
          token="decline"
          label="decline"
          choice={choice}
          tone="danger"
          onSubmit={() => void answer(elicitationBody("decline"), "decline")}
        />
      </div>
    </>
  );
}

// — the shared button ————————————————————————————————————————————————————————————————

const TONE: Record<string, string> = {
  primary:
    "rounded-md bg-stone-900 px-2.5 py-1 text-xs font-medium text-white disabled:opacity-40",
  danger:
    "rounded-md border border-red-300 bg-white px-2.5 py-1 text-xs text-red-700 disabled:opacity-40",
  plain:
    "rounded-md border border-stone-300 bg-white px-2.5 py-1 text-xs text-stone-700 disabled:opacity-40",
};

function Action({
  token,
  label,
  choice,
  disabled,
  tone,
  onSubmit,
}: {
  token: string;
  label: string;
  choice: string | null;
  disabled?: boolean;
  tone: keyof typeof TONE;
  onSubmit: () => void;
}) {
  const busy = choice !== null;
  return (
    <button
      type="button"
      onClick={onSubmit}
      disabled={busy || disabled === true}
      className={TONE[tone] ?? TONE.plain}
    >
      {/* The token that is in flight gets the ellipsis; the others just go quiet. Saying
          "allowing…" on all three would claim three things are happening. */}
      {busy && choice === token ? "…" : label}
    </button>
  );
}
