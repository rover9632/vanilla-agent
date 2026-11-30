import { ChatPanel } from "@/components/ChatPanel";

/**
 * `/chat/<threadId>` — one open thread, plus the reserved `/chat/new` (T5.5).
 *
 * `new` is a sentinel segment, not a thread id: it renders the panel with no thread
 * (`threadId=null`), which then becomes a real thread on first send (the panel replaces
 * the URL to `/chat/<uuid>`). A real thread id is a UUIDv7 and can never equal `new`, so
 * there is no collision to disambiguate.
 *
 * Server component on purpose: `params` is a promise in Next 15+/16 and awaiting it here
 * keeps `ChatPanel`'s props plain serial values. All the interesting behaviour — history
 * load, `active_run` re-attach (reload-safe, T5.4's acceptance path), 404 handling — is in
 * `useChat`.
 */
export default async function ChatThreadPage({
  params,
}: {
  params: Promise<{ threadId: string }>;
}) {
  const { threadId } = await params;
  return <ChatPanel threadId={threadId === "new" ? null : threadId} />;
}
