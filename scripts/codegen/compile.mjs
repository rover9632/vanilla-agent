/**
 * Node half of the TypeScript codegen (docs/plan.md T5.3).
 *
 * `scripts/gen_typescript.py` owns every *decision* — which models are on the wire,
 * how a schema is normalized, what the emitted file looks like — because those
 * decisions have to be reviewable next to the pydantic models they describe and
 * assertable from the service's own test suite. This file exists because
 * `json-schema-to-typescript` and `prettier` are Node packages: it does exactly two
 * mechanical things and nothing else.
 *
 * Contract:
 *
 *   node scripts/codegen/compile.mjs compile <inputs.json>
 *     inputs.json  {"roots": [{"name": "Event", "schema": {...}}, ...]}
 *     stdout       {"toolVersion": "16.0.0",
 *                   "blocks": [{"name": "Event", "ts": "export interface Event …"}]}
 *
 *   node scripts/codegen/compile.mjs format <file.ts>
 *     stdout       <file.ts> reformatted at prettier's own defaults
 *
 * Both exit non-zero with the reason on stderr, so the Python side reports one
 * actionable error instead of pasting a stack trace into a terminal.
 *
 * Compiler options are deliberately the package defaults — including `style`, whose
 * defaults (double quotes, 2-space indent, semicolons) are prettier's defaults too.
 * The `format` step then pins the result to prettier's defaults, because
 * `json-schema-to-typescript` formats with `printWidth: 120` hardcoded: without it, a
 * long union (every run status today) survives codegen wider than prettier accepts,
 * and the first repo-wide `npm run format` in `web/` (T5.4) would dirty a generated
 * file and turn `make lint`'s drift gate red for a reason that has nothing to do with
 * the wire.
 */

import { readFileSync } from 'node:fs';
import path from 'node:path';
import process from 'node:process';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const INSTALLS = path.join(HERE, 'node_modules');

function die(message) {
  process.stderr.write(`compile.mjs: ${message}\n`);
  process.exit(1);
}

const [mode, arg] = process.argv.slice(2);

if (!mode || !arg) {
  die('usage: compile.mjs <compile|format> <path>');
}

if (mode === 'format') {
  let prettier;
  try {
    // Bare specifiers on purpose: Node resolves them from this file's directory, so
    // the driver finds `scripts/codegen/node_modules` whatever the caller's cwd is —
    // and never a deeper path that a package version could rename.
    prettier = await import('prettier');
  } catch (error) {
    die(`prettier is not installed here (${error?.message ?? error}). Run: npm ci --prefix scripts/codegen`);
  }
  const text = readFileSync(arg, 'utf8');
  const formatted = await prettier.format(text, {
    parser: 'typescript',
    filepath: arg,
  });
  process.stdout.write(formatted);
  process.exit(0);
}

if (mode !== 'compile') {
  die(`unknown mode ${mode} (expected compile or format)`);
}

let compile;
try {
  ({ compile } = await import('json-schema-to-typescript'));
} catch (error) {
  die(
    `json-schema-to-typescript is not installed here (${error?.message ?? error}). Run:\n` +
      '  npm ci --prefix scripts/codegen',
  );
}

const pkg = JSON.parse(readFileSync(path.join(INSTALLS, 'json-schema-to-typescript', 'package.json'), 'utf8'));

const { roots } = JSON.parse(readFileSync(arg, 'utf8'));
if (!Array.isArray(roots) || roots.length === 0) {
  die(`${arg} must carry a non-empty "roots" array`);
}

const blocks = [];
for (const { name, schema } of roots) {
  let ts;
  try {
    // `bannerComment: ''` — the Python side writes one header for the whole file
    // rather than a banner per type.
    ts = await compile(schema, name, { bannerComment: '' });
  } catch (error) {
    die(`failed to compile ${name}: ${error?.message ?? error}`);
  }
  blocks.push({ name, ts });
}

process.stdout.write(JSON.stringify({ toolVersion: pkg.version, blocks }));
