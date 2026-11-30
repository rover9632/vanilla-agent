import type { Metadata } from "next";

import "./globals.css";

/**
 * The document shell.
 *
 * Kept a server component on purpose: it renders static chrome only, so the auth state
 * (a cookie read on the client, §8.1) never tempts this file into becoming dynamic. Every
 * route that needs to know who is logged in asks for itself — `useSession`, not a provider
 * threaded through here. A context provider would be the wrong tool at this size: there is
 * exactly one consumer per page, and the session's *facts* come from `/auth/me`, which the
 * server could not fetch anyway without a cookie-forwarding proxy pass.
 */
export const metadata: Metadata = {
  title: "vanilla-agent",
  description: "Chat with a framework-free agent service.",
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body className="min-h-screen font-sans">{children}</body>
    </html>
  );
}
