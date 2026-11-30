"use client";

/**
 * The chat shell: sidebar rail + whatever thread page is below (T5.5).
 *
 * A layout, not a shared component, for one reason: the sidebar must survive thread
 * switches. Rendered per page, every `/chat/<a>` → `/chat/<b>` click would unmount it
 * and refetch the list *and* `/capabilities` before painting the new conversation —
 * two requests of spinners to re-show the same chrome. As a layout it mounts once for
 * the whole `/chat` segment, and the switch cost is exactly the panel below it.
 *
 * The active-row highlight comes from `lib/activeThread`, not `usePathname`. With
 * `cacheComponents` on, a URL-data hook in this client layout re-suspended the subtree
 * on every navigation and left a hidden duplicate panel (see `next.config.ts`); the
 * module store keeps this layout free of router data so it stays mounted and stable
 * across thread switches.
 */

import { Sidebar } from "@/components/Sidebar";

export default function ChatLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <div className="flex h-screen w-full">
      <Sidebar />
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}
