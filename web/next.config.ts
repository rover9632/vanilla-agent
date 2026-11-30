import type { NextConfig } from "next";

/**
 * Where the service listens.
 *
 * The browser never talks to this origin directly: every `/api/v1/*` request is
 * proxied (see `rewrites` below), so from the page's point of view the API is
 * same-origin. That is what makes the §8.1 session cookie work — it is
 * `SameSite=Lax`, so a cross-origin `fetch` from `:3000` to `:8000` would simply
 * not carry it, and the fix is *not* `SameSite=None` + CORS (which would widen
 * the CSRF surface for a convenience of local development). One dev-time proxy
 * now, one reverse proxy at deploy time (T13.6), same shape either way.
 *
 * Overridable because a deployment that terminates TLS and serves both apps under
 * one host has nothing left to rewrite: point it at whatever the service's own
 * bind address is (`LISTEN_ADDR`, docs/plan.md §11).
 */
const API_ORIGIN = process.env.VANILLA_API_ORIGIN ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  // `cacheComponents` / `partialPrefetching` (Next 16 experimental, both shipped ON by
  // create-next-app at T5.5's scaffold) are turned OFF here. The browser smoke found the
  // PPR behavior incompatible with this app's one client-fetched, param-driven route
  // (`/chat/[threadId]`): on a same-route param change the server re-runs `await params`
  // and renders the new tree into a hidden container while the old one lingers — so a
  // thread switch left a `display:none` duplicate `ChatPanel` mounted (a second live
  // `useChat`), and a "new thread" navigation issued during a run's terminal-frame update
  // sometimes never fired its RSC request (5/5 in a headless repro). Neither experiment
  // (`usePathname` removal, `partialPrefetching` off) cleared it; disabling
  // `cacheComponents` does. The cost is zero for THIS app: nothing uses `use cache`, all
  // data is client-fetched from `/api/v1`, so PPR offered no benefit to trade against the
  // navigation fragility. Revisit if a future milestone adds server-rendered content.
  // Next 16 dev refuses to serve its client resources to an origin it does not own, and
  // `http://127.0.0.1:3000` is not the same origin as the server's `localhost` bind. The
  // failure is silent and total: the page renders (server HTML), then stays inert, because
  // hydration never happens — no click works and the only clue is a refused HMR socket.
  // Allow both spellings of loopback so the panel behaves the same whichever one is typed.
  allowedDevOrigins: ["localhost", "127.0.0.1"],
  // `next dev` otherwise writes an AGENTS.md into web/ describing how to work on a
  // generated Next app. This repo's agent-facing instructions are the root CLAUDE.md and
  // docs/plan.md, and a tool-generated file appearing at every `make dev` is not something
  // to keep out of the commit with .gitignore.
  agentRules: false,
  // The black "N" badge `next dev` floats in the bottom-left corner. It is a framework
  // affordance for the generated-app experience, not something this product ships; the
  // chat panel owns that corner visually, so the badge is noise. Dev errors still surface
  // in the terminal and the browser console — the badge is not the only signal.
  devIndicators: false,
  turbopack: {
    // Tailwind v4 as a Turbopack rule (no `postcss.config` — that is the v4
    // wiring create-next-app emits for Next 16; dropping it silently yields an
    // unstyled build, which is why it survives the pruning of the scaffold).
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async rewrites() {
    return [
      // §7's whole HTTP surface lives under the version prefix. `/healthz` deliberately does
      // not (a load balancer probes it without knowing the API version, §7's exemption list),
      // and it is proxied for the *deployment's* benefit — an operator's "is the public path
      // up" check reaches the process through the same door a user does. No page calls it.
      { source: "/api/v1/:path*", destination: `${API_ORIGIN}/api/v1/:path*` },
      { source: "/healthz", destination: `${API_ORIGIN}/healthz` },
    ];
  },
};

export default nextConfig;
