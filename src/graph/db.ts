/**
 * The one place that talks to Relate.
 *
 * The agent only ever opens the graph READ-ONLY: Relate refuses writes and
 * checkpoints on a `readOnly` handle, and any number of read-only handles may
 * share one `.rl` file. Tools get plain-JSON rows back (see `sanitize`), so the
 * results are safe to hand to an LLM and to checkpoint as Dapr activity output.
 */
import { createRequire } from 'node:module';
import { accessSync, constants, existsSync } from 'node:fs';
import path from 'node:path';

import type * as RelateTypes from '@relate/relate';

// @relate/relate ships CommonJS; createRequire keeps us honest under ESM.
const require = createRequire(import.meta.url);
const relate: typeof RelateTypes = require('@relate/relate');

export const DEFAULT_GRAPH_PATH = path.resolve(process.env['GRAPH_PATH'] ?? 'data/orbital.rl');

/** Hard caps so one tool call can't flood the model's context window. */
export const MAX_ROWS = Number(process.env['GRAPH_MAX_ROWS'] ?? 50);
export const STATEMENT_TIMEOUT_MS = Number(process.env['GRAPH_TIMEOUT_MS'] ?? 5000);

export type Row = Record<string, unknown>;
type Params = Record<string, RelateTypes.ParamValue>;

let conn: RelateTypes.Connection | undefined;

/**
 * Lazily open the shared read-only connection. Opened once per process:
 * Relate file stores are released only on close, so reopening is wasteful.
 */
export function graph(): RelateTypes.Connection {
  if (conn) return conn;
  if (!existsSync(DEFAULT_GRAPH_PATH)) {
    throw new Error(
      `Graph not found at ${DEFAULT_GRAPH_PATH}. Run \`npm run graph:build\` first (or set GRAPH_PATH).`,
    );
  }
  try {
    accessSync(DEFAULT_GRAPH_PATH, constants.R_OK);
  } catch {
    // Relate itself only says "internal error" for an unreadable file.
    throw new Error(
      `Graph at ${DEFAULT_GRAPH_PATH} is not readable by this process (uid ${process.getuid?.()}). ` +
        'Make it world-readable (chmod a+r), e.g. when a container runs as a different user.',
    );
  }
  const db = relate.Database.open(DEFAULT_GRAPH_PATH, { readOnly: true });
  conn = db.connect();
  conn.setStatementTimeout(STATEMENT_TIMEOUT_MS);
  return conn;
}

/** Run a read query and return sanitized, row-capped results. */
export function read(cypher: string, params: Params = {}, limit = MAX_ROWS): Row[] {
  const result = graph().query(cypher, params);
  return result.rows.slice(0, limit).map((r) => sanitize(r) as Row);
}

/**
 * Guard for LLM-written Cypher: plan it with EXPLAIN (never executes) and
 * refuse anything the planner doesn't classify as a pure read. The handle is
 * read-only anyway — this just gives the model a clear, early error.
 */
export function assertReadOnly(cypher: string, params: Params = {}): void {
  const plan = graph().query(`EXPLAIN ${cypher}`, params);
  if (plan.queryType !== 'r') {
    throw new Error(
      `Only read queries are allowed (planner classified this as "${plan.queryType}"). Use MATCH/RETURN.`,
    );
  }
}

/** Some useful metadata the build script stores on a singleton :Meta node. */
export function graphMeta(): { embedder: string | null; dims: number | null; builtAt: string | null } {
  const [m] = read('MATCH (m:Meta) RETURN m.embedder AS embedder, m.dims AS dims, m.builtAt AS builtAt');
  return {
    embedder: (m?.['embedder'] as string) ?? null,
    dims: (m?.['dims'] as number) ?? null,
    builtAt: (m?.['builtAt'] as string) ?? null,
  };
}

const DROP_KEYS = new Set(['embedding']);
const MAX_STRING = 1500;

/**
 * Turn Relate's typed values into small, plain JSON:
 *  - bigint            -> number (or string if unsafe)
 *  - nodes/rels        -> {labels|type, ...properties} minus embeddings
 *  - Cypher temporals  -> ISO-ish strings via toString()
 *  - long strings      -> truncated
 */
export function sanitize(v: unknown): unknown {
  if (v === null || v === undefined) return null;
  if (typeof v === 'bigint') {
    return v <= BigInt(Number.MAX_SAFE_INTEGER) && v >= BigInt(Number.MIN_SAFE_INTEGER) ? Number(v) : v.toString();
  }
  if (typeof v === 'string') return v.length > MAX_STRING ? `${v.slice(0, MAX_STRING)}…` : v;
  if (typeof v !== 'object') return v;
  if (Array.isArray(v)) {
    // A long numeric array is almost certainly an embedding — don't ship it.
    if (v.length > 32 && v.every((x) => typeof x === 'number')) return `[${v.length} numbers]`;
    return v.slice(0, MAX_ROWS).map(sanitize);
  }
  const obj = v as Record<string, unknown>;
  if (obj['kind'] === 'node') {
    return { _labels: obj['labels'], ...(sanitize(obj['properties']) as object) };
  }
  if (obj['kind'] === 'relationship') {
    return { _type: obj['type'], ...(sanitize(obj['properties']) as object) };
  }
  if (Object.getPrototypeOf(obj) !== Object.prototype) {
    // CypherDate, CypherDateTime, CypherPoint, CypherVector, ... (typed classes)
    const p = Object.fromEntries(Object.entries(obj).map(([k, x]) => [k, sanitize(x)])) as Record<string, unknown>;
    const pad = (n: unknown, w = 2) => String(n).padStart(w, '0');
    if ('year' in p && 'month' in p && 'day' in p && !('hour' in p)) return `${p['year']}-${pad(p['month'])}-${pad(p['day'])}`;
    if ('year' in p && 'hour' in p) {
      return `${p['year']}-${pad(p['month'])}-${pad(p['day'])}T${pad(p['hour'])}:${pad(p['minute'])}:${pad(p['second'])}`;
    }
    if ('values' in p) return `[vector]`;
    return p;
  }
  const out: Record<string, unknown> = {};
  for (const [k, val] of Object.entries(obj)) {
    if (!DROP_KEYS.has(k)) out[k] = sanitize(val);
  }
  return out;
}
