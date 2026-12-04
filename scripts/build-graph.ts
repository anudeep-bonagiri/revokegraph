/**
 * Build data/orbital.rl from data/seed/entities.json + data/docs/**.md
 *
 *   npm run graph:build                    # hash embeddings (offline)
 *   EMBEDDER=openai npm run graph:build    # real embeddings
 *
 * The result is a two-layer graph — the classic GraphRAG shape:
 *
 *   Domain graph   (:Team)<-[:OWNED_BY]-(:Service)-[:DEPENDS_ON]->(:Service)
 *                  (:Person)-[:MEMBER_OF|ON_CALL_FOR]->(:Team)
 *                  (:Incident)-[:ROOT_CAUSE|IMPACTED]->(:Service)
 *                  (:Person)-[:RESPONDED_TO]->(:Incident)-[:USED_RUNBOOK]->(:Runbook)-[:APPLIES_TO]->(:Service)
 *
 *   Lexical graph  (:Document)-[:HAS_CHUNK]->(:Chunk)-[:MENTIONS]->(any :Entity)
 *                  (:Document)-[:ABOUT]->(:Incident|:Runbook)
 *
 * Every domain node also carries the :Entity label plus `id` and `name`, so
 * tools can treat them uniformly. Entity linking here is plain string
 * matching — swapping it for LLM extraction is a great hackathon riff.
 */
import '../src/env';
import { createRequire } from 'node:module';
import { readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import path from 'node:path';

import type * as RelateTypes from '@relate/relate';
import { embedderByName } from '../src/graph/embed';

const require = createRequire(import.meta.url);
const { Database }: typeof RelateTypes = require('@relate/relate');

const OUT = path.resolve(process.env['GRAPH_PATH'] ?? 'data/orbital.rl');
const SEED = path.resolve('data/seed/entities.json');
const DOCS = path.resolve('data/docs');
const embedder = embedderByName(process.env['EMBEDDER']);

type Seed = {
  teams: { id: string; name: string; description: string; channel: string }[];
  people: { id: string; name: string; role: string; team: string; onCall: boolean }[];
  services: { id: string; name: string; tier: number; language: string; team: string; description: string }[];
  dependencies: [string, string, string][];
  runbooks: { id: string; title: string; services: string[] }[];
  incidents: {
    id: string; title: string; severity: string; date: string; durationMin: number;
    rootCause: string; impacted: string[]; responders: [string, string][]; runbooks: string[];
  }[];
};

// ---------------------------------------------------------------- docs
type Doc = { id: string; title: string; kind: string; date: string | null; about: string[]; chunks: { heading: string; text: string }[] };

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((f) => {
    const p = path.join(dir, f);
    return statSync(p).isDirectory() ? walk(p) : p.endsWith('.md') ? [p] : [];
  });
}

/** Tiny frontmatter parser: `key: value`, `key: "quoted"`, `key: [a, b]`. */
function parseDoc(file: string): Doc {
  const raw = readFileSync(file, 'utf8');
  const m = raw.match(/^---\n([\s\S]*?)\n---\n([\s\S]*)$/);
  const fm: Record<string, string | string[]> = {};
  const body = m ? m[2]! : raw;
  for (const line of (m?.[1] ?? '').split('\n')) {
    const kv = line.match(/^(\w+):\s*(.*)$/);
    if (!kv) continue;
    const val = kv[2]!.trim();
    fm[kv[1]!] = val.startsWith('[')
      ? val.slice(1, -1).split(',').map((s) => s.trim()).filter(Boolean)
      : val.replace(/^"(.*)"$/, '$1');
  }
  // One chunk per "## " section. Swap for a token-window splitter if you like.
  const chunks = body
    .split(/^## /m)
    .map((s) => s.trim())
    .filter(Boolean)
    .map((s) => {
      const [heading, ...rest] = s.split('\n');
      return { heading: heading!.replace(/^#+\s*/, '').trim(), text: rest.join('\n').trim() };
    })
    .filter((c) => c.text.length > 0);
  const id = (fm['id'] as string) ?? path.basename(file, '.md');
  return {
    id,
    title: (fm['title'] as string) ?? id,
    kind: (fm['kind'] as string) ?? 'note',
    date: (fm['date'] as string) ?? null,
    about: (fm['about'] as string[]) ?? [],
    chunks,
  };
}

// ---------------------------------------------------------------- build
async function main() {
  const seed: Seed = JSON.parse(readFileSync(SEED, 'utf8'));
  const docs = walk(DOCS).map(parseDoc);

  rmSync(OUT, { recursive: true, force: true });
  const db = Database.open(OUT);
  const c = db.connect();
  const q = (cypher: string, params: Record<string, RelateTypes.ParamValue> = {}) => c.query(cypher, params);

  // --- domain graph
  q(`UNWIND $rows AS r CREATE (:Entity:Team {id: r.id, name: r.name, description: r.description, channel: r.channel})`, { rows: seed.teams });
  q(`UNWIND $rows AS r CREATE (:Entity:Person {id: r.id, name: r.name, role: r.role})`, { rows: seed.people });
  q(`UNWIND $rows AS r
     MATCH (p:Person {id: r.id}), (t:Team {id: r.team})
     CREATE (p)-[:MEMBER_OF]->(t)
     FOREACH (_ IN CASE WHEN r.onCall THEN [1] ELSE [] END | CREATE (p)-[:ON_CALL_FOR]->(t))`, { rows: seed.people });
  q(`UNWIND $rows AS r
     MATCH (t:Team {id: r.team})
     CREATE (:Entity:Service {id: r.id, name: r.name, tier: r.tier, language: r.language, description: r.description})-[:OWNED_BY]->(t)`, { rows: seed.services });
  q(`UNWIND $rows AS r
     MATCH (a:Service {id: r[0]}), (b:Service {id: r[1]})
     CREATE (a)-[:DEPENDS_ON {mode: r[2]}]->(b)`, { rows: seed.dependencies });
  q(`UNWIND $rows AS r
     CREATE (rb:Entity:Runbook {id: r.id, name: r.title, title: r.title})
     WITH rb, r UNWIND r.services AS sid
     MATCH (s:Service {id: sid}) CREATE (rb)-[:APPLIES_TO]->(s)`, { rows: seed.runbooks });
  q(`UNWIND $rows AS r
     MATCH (root:Service {id: r.rootCause})
     CREATE (i:Entity:Incident {id: r.id, name: r.id + ': ' + r.title, title: r.title, severity: r.severity,
                                date: date(r.date), durationMin: r.durationMin})-[:ROOT_CAUSE]->(root)
     WITH i, r
     CALL (i, r) { UNWIND r.impacted AS sid MATCH (s:Service {id: sid}) CREATE (i)-[:IMPACTED]->(s) }
     CALL (i, r) { UNWIND r.responders AS pr MATCH (p:Person {id: pr[0]}) CREATE (p)-[:RESPONDED_TO {role: pr[1]}]->(i) }
     CALL (i, r) { UNWIND r.runbooks AS rid MATCH (rb:Runbook {id: rid}) CREATE (i)-[:USED_RUNBOOK]->(rb) }`, { rows: seed.incidents });

  // --- lexical graph
  const allChunks = docs.flatMap((d) => d.chunks.map((ch, i) => ({ doc: d, seq: i, ...ch })));
  const vectors = await embedder.embed(allChunks.map((ch) => `${ch.doc.title}\n${ch.heading}\n${ch.text}`));

  q(`UNWIND $rows AS r CREATE (:Document {id: r.id, name: r.title, title: r.title, kind: r.kind, date: r.date})`, {
    rows: docs.map((d) => ({ id: d.id, title: d.title, kind: d.kind, date: d.date })),
  });
  q(`UNWIND $rows AS r
     MATCH (d:Document {id: r.doc}), (e:Entity {id: r.about})
     CREATE (d)-[:ABOUT]->(e)`, { rows: docs.flatMap((d) => d.about.map((a) => ({ doc: d.id, about: a }))) });
  q(`UNWIND $rows AS r
     MATCH (d:Document {id: r.doc})
     CREATE (d)-[:HAS_CHUNK]->(:Chunk {id: r.id, seq: r.seq, heading: r.heading, text: r.text, embedding: r.embedding})`, {
    rows: allChunks.map((ch, i) => ({
      doc: ch.doc.id, id: `${ch.doc.id}#${ch.seq}`, seq: ch.seq, heading: ch.heading, text: ch.text, embedding: vectors[i]!,
    })),
  });

  // --- entity linking (naive): an entity is mentioned if its name appears verbatim.
  const entities = q(`MATCH (e:Entity) RETURN e.id AS id, e.name AS name, labels(e) AS labels`).rows as { id: string; name: string; labels: string[] }[];
  const aliases = entities.flatMap((e) => {
    if (e.labels.includes('Incident')) return [{ id: e.id, alias: e.id }];       // "INC-104"
    if (e.labels.includes('Runbook')) return [{ id: e.id, alias: `"${e.name}"` }]; // quoted titles
    return [{ id: e.id, alias: e.name }];
  });
  const mentions = allChunks.flatMap((ch) =>
    aliases
      .filter(({ alias }) => new RegExp(`(^|[^\\w-])${alias.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}([^\\w-]|$)`).test(`${ch.heading}\n${ch.text}`))
      .map(({ id }) => ({ chunk: `${ch.doc.id}#${ch.seq}`, entity: id })),
  );
  q(`UNWIND $rows AS r
     MATCH (c:Chunk {id: r.chunk}), (e:Entity {id: r.entity})
     MERGE (c)-[:MENTIONS]->(e)`, { rows: mentions });

  // --- indexes
  q(`CREATE FULLTEXT INDEX chunk_text FOR (c:Chunk) ON EACH [c.heading, c.text]`);
  q(`CREATE FULLTEXT INDEX entity_text FOR (e:Entity) ON EACH [e.name, e.description, e.title]`);
  q(`CREATE VECTOR INDEX chunk_embedding FOR (c:Chunk) ON (c.embedding)
     OPTIONS {indexConfig: {\`vector.dimensions\`: ${embedder.dims}, \`vector.similarity_function\`: 'cosine'}}`);

  q(`CREATE (:Meta {embedder: $embedder, dims: $dims, builtAt: $builtAt})`, {
    embedder: embedder.name, dims: embedder.dims, builtAt: new Date().toISOString(),
  });

  db.checkpoint();

  const counts = q(`MATCH (n) UNWIND labels(n) AS l RETURN l AS label, count(*) AS n ORDER BY label`).rows;
  const rels = q(`MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS n ORDER BY type`).rows;
  console.log(`Built ${OUT} (embedder: ${embedder.name}, ${embedder.dims} dims)`);
  console.table(counts);
  console.table(rels);
}

await main();
