import { redirect } from "next/navigation";

/**
 * `/chat` is a server redirect to `/chat/new`, not a screen (T5.5).
 *
 * Why not render the new-thread panel *here*: the browser smoke found that a client
 * `router.push`/`<Link>` from a `/chat/<id>` sibling back to the **static `/chat` parent**
 * wedges under `cacheComponents` — the navigation never fires its RSC request when it
 * lands right after a run settles (5/5). Sibling-to-sibling transitions (`/chat/<a>` →
 * `/chat/<b>`, and the create-time `/chat/new` → `/chat/<id>`) are reliable. So "new
 * thread" is a dynamic sibling `/chat/new` handled by the `[threadId]` route, and this
 * static path only serves cold visits (typed URL, root signpost) by redirecting — a
 * server hop, never a client transition to the parent.
 */
export default function ChatIndexPage() {
  redirect("/chat/new");
}
