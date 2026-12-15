/**
 * The composer's staged-attachment chips, held OUTSIDE React state.
 *
 * Why a module and not `useState`: on bare `/chat` the first upload *creates
 * the thread* (`useChat.upload`), which flips the panel's active id and the
 * route (`/chat` → `/chat/<id>`). A component-local chip list dies in that
 * transition — the composer remounts mid-upload, the chips vanish (the bug
 * this module exists for), and the in-flight progress callbacks would close
 * over a `setState` belonging to an unmounted instance. Staging is a fact
 * about the *conversation*, not about one component instance, so it lives at
 * module scope; components subscribe with `useSyncExternalStore` and any
 * promise from any (even dead) instance updates the same store.
 *
 * Ownership: chips belong to the thread they will be sent to — `null` while
 * staged on bare `/chat`, adopted to the real id the moment the upload births
 * the thread. A composer bound to a different thread sees an empty tray (the
 * staged rows of the other conversation are nobody's business here; they
 * expire via the server's TTL, T14.4). Adding a chip under a different owner
 * *replaces* the tray: one conversation's draft at a time, matching the one
 * composer on screen.
 */

export type DraftStatus = "uploading" | "ready" | "error";

export interface DraftChip {
  key: string;
  name: string;
  size: number;
  status: DraftStatus;
  /** 0..1 while uploading; 1 once ready. */
  progress: number;
  attachmentId: string | null;
  error: string | null;
}

export interface DraftState {
  /** Thread the chips belong to; `null` = staged on bare `/chat`. */
  owner: string | null;
  chips: DraftChip[];
}

let state: DraftState = { owner: null, chips: [] };
const listeners = new Set<() => void>();

function set(next: DraftState): void {
  state = next;
  for (const listener of [...listeners]) listener();
}

export function subscribeAttachDraft(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** `useSyncExternalStore` snapshot: one immutable object per mutation. */
export function getAttachDraft(): DraftState {
  return state;
}

/** The chips a composer bound to `owner` may show (and send). */
export function chipsFor(draft: DraftState, owner: string | null): DraftChip[] {
  return draft.owner === owner ? draft.chips : [];
}

export function addChip(owner: string | null, chip: DraftChip): void {
  // Staging under a new owner starts a fresh tray: the previous
  // conversation's chips are hidden either way, and keeping two trays would
  // promise sends this composer cannot make.
  const base = state.owner === owner ? state.chips : [];
  set({ owner, chips: [...base, chip] });
}

export function patchChip(key: string, patch: Partial<DraftChip>): void {
  set({
    ...state,
    chips: state.chips.map((chip) =>
      chip.key === key ? { ...chip, ...patch } : chip,
    ),
  });
}

export function removeChip(key: string): void {
  set({ ...state, chips: state.chips.filter((chip) => chip.key !== key) });
}

/**
 * The bare-`/chat` upload just created the thread: the chips already in the
 * tray — and the in-flight uploads still resolving — now belong to it. No-op
 * unless the tray is bare, so a later stray call cannot steal a real
 * conversation's chips.
 */
export function adoptAttachDraft(threadId: string): void {
  if (state.owner === null && state.chips.length > 0) {
    set({ ...state, owner: threadId });
  }
}

/** The accepted send consumed its references: drop the tray it sent from. */
export function clearAttachDraft(owner: string | null): void {
  if (state.owner === owner) set({ owner, chips: [] });
}
