import { fileURLToPath } from "node:url";

import { defineConfig } from "vitest/config";

/**
 * Test config for the frontend's logic layer (docs/plan.md §10's 前端 row: vitest for
 * reducer / sse 解帧 / store, `tsc --noEmit` strict for types).
 *
 * `environment: "node"` is a decision, not an omission: `reduce.ts` and `sse.ts` are
 * written against platform primitives (`ReadableStream`, `TextDecoder`, `crypto`) that
 * Node 24 and the browser both provide, so the same cases run without a DOM shim.
 * Component rendering tests (T5.5) will need jsdom and add it as `environment` on those
 * files, not here.
 *
 * The `@` alias mirrors tsconfig.json's `paths`; without it a module under test that
 * imports `@/lib/...` resolves for `tsc` and fails for vitest, which is a confusing way
 * to discover the two had drifted.
 */
export default defineConfig({
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  test: {
    environment: "node",
    include: ["src/**/*.test.ts", "src/**/*.test.tsx"],
  },
});
