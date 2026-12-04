/**
 * GraphRAG tools for Mastra agents, backed by the read-only Relate graph.
 *
 * Retrieval pattern ("local search"):
 *   1. searchKnowledge  — hybrid (full-text + vector) search over text chunks,
 *                         returning each hit WITH the entities it mentions
 *   2. exploreNeighborhood / findConnection — walk the domain graph from those
 *                         entities to pull in structure the text never states
 *   3. runCypher        — escape hatch for precise questions (counts, paths,
 *                         aggregations), guarded to read-only
 *
 * Add your own: a tool is just a parameterised Cypher query + a zod schema.
 * Keep outputs small; they go into the model's context and (in durable mode)
 * into a Dapr workflow checkpoint.
 */
import { createTool } from '@mastra/core/tools';
import { z } from 'zod';

import { assertReadOnly, graphMeta, read, type Row } from '../graph/db';
import { embedderByName } from '../graph/embed';

/** Free text -> safe full-text query (implicit OR of words, no operators). */
function ftQuery(text: string): string {
  const words = text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
  return words.length ? words : '*';
}

/**
 * Resolve what the model passed (an id like "svc-checkout" OR a name like
 * "checkout-api", "Ada Okafor", "Crust") to an entity id. Weaker models often
 * pass names; failing on that made them give up (see `npm run bench`).
 * Unknown refs come back with full-text suggestions so the model can retry.
 */
function resolveRef(ref: string): { id: string } | { error: string } {
  const [hit] = read(
    `MATCH (e:Entity) WHERE e.id = $r OR toLower(e.name) = toLower($r) OR toLower(e.title) = toLower($r)
     RETURN e.id AS id LIMIT 1`,
    { r: ref.trim() },
  );
  if (hit) return { id: hit['id'] as string };
  const suggestions = read(
    `MATCH (e:Entity) SEARCH e IN (FULLTEXT INDEX entity_text FOR $q LIMIT 5) SCORE AS score
     RETURN e.id AS id, e.name AS name`,
    { q: ftQuery(ref) },
  );
  return {
    error:
      `No entity matches "${ref}".` +
      (suggestions.length
        ? ` Did you mean: ${suggestions.map((x) => `${x['name']} (${x['id']})`).join(', ')}?`
        : ' Use findEntities to look it up.'),
  };
}

// ---------------------------------------------------------------- describeGraph
export const describeGraph = createTool({
  id: 'describeGraph',
  description:
    'Describe the knowledge graph: node labels with counts, relationship patterns, and example property keys. ' +
    'Call this first if you are unsure what is in the graph or before writing Cypher.',
  inputSchema: z.object({}),
  execute: async () => {
    const labels = read(
      `MATCH (n) UNWIND labels(n) AS label WITH label, count(*) AS count, collect(n)[0] AS sample
       RETURN label, count, [k IN keys(sample) WHERE k <> 'embedding'] AS properties ORDER BY label`,
    );
    const patterns = read(
      `MATCH (a)-[r]->(b)
       WITH [x IN labels(a) WHERE x <> 'Entity'][0] AS from, type(r) AS rel, [x IN labels(b) WHERE x <> 'Entity'][0] AS to
       RETURN from, rel, to, count(*) AS count ORDER BY rel, from, to`,
    );
    return {
      labels,
      patterns,
      notes: [
        'Every domain node (Team, Person, Service, Incident, Runbook) also has the :Entity label and `id` + `name` properties.',
        'Text lives in (:Document)-[:HAS_CHUNK]->(:Chunk {text}); chunks link to entities via [:MENTIONS].',
        'Incident.date is a Cypher DATE; compare with date("2026-10-01").',
      ],
    };
  },
});

// ---------------------------------------------------------------- searchKnowledge
const hitSchema = z.object({
  chunkId: z.string(),
  document: z.string(),
  kind: z.string().nullable(),
  section: z.string().nullable(),
  text: z.string(),
  score: z.number(),
  mentions: z.array(z.object({ id: z.string(), name: z.string(), type: z.string() })),
});

export const searchKnowledge = createTool({
  id: 'searchKnowledge',
  description:
    'Search postmortems, runbooks and architecture docs. Hybrid full-text + vector search over text chunks, ' +
    'fused with reciprocal-rank fusion. Each hit includes the entities (services, people, teams, incidents, runbooks) ' +
    'it mentions — use their ids with exploreNeighborhood to follow the graph.',
  inputSchema: z.object({
    query: z.string().describe('Natural-language search query'),
    k: z.number().int().min(1).max(10).default(5).describe('How many chunks to return'),
  }),
  outputSchema: z.object({
    hits: z.array(hitSchema),
    mode: z.enum(['vector+fulltext', 'fulltext only']),
    note: z.string().optional(),
  }),
  execute: async ({ query, k }) => {
    const pool = Math.max(k * 3, 10);

    const lexical = read(
      `MATCH (c:Chunk) SEARCH c IN (FULLTEXT INDEX chunk_text FOR $q LIMIT ${pool}) SCORE AS score
       RETURN c.id AS id`,
      { q: ftQuery(query) },
    );

    // Vector half. If the embedder fails (no key, endpoint without /embeddings,
    // quota), degrade to full-text only rather than failing the whole search.
    let semantic: Row[] = [];
    let note: string | undefined;
    const meta = graphMeta();
    try {
      const [vec] = await embedderByName(meta.embedder).embed([query]);
      semantic = read(
        `MATCH (c:Chunk) SEARCH c IN (VECTOR INDEX chunk_embedding FOR $v LIMIT ${pool}) SCORE AS score
         RETURN c.id AS id`,
        { v: vec! },
      );
    } catch (err) {
      note = `vector search unavailable (${meta.embedder} embedder: ${err instanceof Error ? err.message.slice(0, 160) : String(err)}); full-text only`;
      console.warn(`[searchKnowledge] embedding failed, falling back to full-text: ${note}`);
    }

    // Reciprocal-rank fusion (k=60). Relate can also do this server-side with
    // SEARCH ... COMBINE (...) USING WRRF — try it as a riff.
    const fused = new Map<string, number>();
    for (const list of [lexical, semantic]) {
      list.forEach((r, rank) => fused.set(r['id'] as string, (fused.get(r['id'] as string) ?? 0) + 1 / (60 + rank + 1)));
    }
    const top = [...fused.entries()].sort((a, b) => b[1] - a[1]).slice(0, k);
    const mode: 'vector+fulltext' | 'fulltext only' = note ? 'fulltext only' : 'vector+fulltext';
    console.log(
      `[searchKnowledge] mode=${mode} embedder=${meta.embedder} lexical=${lexical.length} vector=${semantic.length} hits=${top.length}`,
    );
    if (top.length === 0) return { hits: [], mode, note };

    const rows = read(
      `UNWIND $ids AS cid
       MATCH (d:Document)-[:HAS_CHUNK]->(c:Chunk {id: cid})
       OPTIONAL MATCH (c)-[:MENTIONS]->(e:Entity)
       WITH d, c, collect(DISTINCT {id: e.id, name: e.name, type: [x IN labels(e) WHERE x <> 'Entity'][0]}) AS mentions
       RETURN c.id AS chunkId, d.title AS document, d.kind AS kind, c.heading AS section, c.text AS text,
              [m IN mentions WHERE m.id IS NOT NULL] AS mentions`,
      { ids: top.map(([id]) => id) },
    );
    const byId = new Map(rows.map((r) => [r['chunkId'] as string, r]));
    return {
      mode,
      note,
      hits: top
        .map(([id, score]) => ({ ...(byId.get(id) as Row), score: Math.round(score * 10000) / 10000 }))
        .filter((h) => (h as Row)['chunkId']) as z.infer<typeof hitSchema>[],
    };
  },
});

// ---------------------------------------------------------------- findEntities
export const findEntities = createTool({
  id: 'findEntities',
  description:
    'Find services, teams, people, incidents or runbooks by (fuzzy) name or description. Returns ids to use with other tools.',
  inputSchema: z.object({
    query: z.string().describe('Name or keywords, e.g. "checkout", "Ada", "kafka lag"'),
    type: z.enum(['Service', 'Team', 'Person', 'Incident', 'Runbook']).optional().describe('Restrict to one type'),
    k: z.number().int().min(1).max(20).default(8),
  }),
  execute: async ({ query, type, k }) => {
    const rows = read(
      `MATCH (e:Entity) SEARCH e IN (FULLTEXT INDEX entity_text FOR $q LIMIT 50) SCORE AS score
       WITH e, score, [x IN labels(e) WHERE x <> 'Entity'][0] AS type
       WHERE $type IS NULL OR type = $type
       RETURN e.id AS id, e.name AS name, type, e.description AS description, score
       ORDER BY score DESC LIMIT $k`,
      { q: ftQuery(query), type: type ?? null, k },
    );
    return { entities: rows };
  },
});

// ---------------------------------------------------------------- exploreNeighborhood
export const exploreNeighborhood = createTool({
  id: 'exploreNeighborhood',
  description:
    'Show everything directly connected to an entity: owners, dependencies, dependents, incidents, responders, runbooks, ' +
    'on-call people. Set includeDocs to also list documents that mention it.',
  inputSchema: z.object({
    id: z.string().describe('Entity id or name, e.g. "svc-checkout" or "checkout-api", "team-crust" or "Crust", "Ada Okafor", "INC-104"'),
    includeDocs: z.boolean().default(false),
    limit: z.number().int().min(1).max(100).default(40),
  }),
  execute: async ({ id: ref, includeDocs, limit }) => {
    const resolved = resolveRef(ref);
    if ('error' in resolved) return resolved;
    const { id } = resolved;
    const [self] = read(
      `MATCH (n:Entity {id: $id}) RETURN n AS entity, [x IN labels(n) WHERE x <> 'Entity'][0] AS type`,
      { id },
    );
    if (!self) return { error: `No entity with id "${id}". Use findEntities to look it up.` };
    const edges = read(
      `MATCH (n:Entity {id: $id})-[r]-(m:Entity)
       RETURN CASE WHEN startNode(r) = n THEN 'out' ELSE 'in' END AS direction, type(r) AS rel,
              properties(r) AS relProps, m.id AS id, m.name AS name, [x IN labels(m) WHERE x <> 'Entity'][0] AS type
       ORDER BY rel, name LIMIT $limit`,
      { id, limit },
    );
    const docs = includeDocs
      ? read(
          `MATCH (n:Entity {id: $id})<-[:MENTIONS]-(:Chunk)<-[:HAS_CHUNK]-(d:Document)
           RETURN d.title AS document, d.kind AS kind, count(*) AS mentions ORDER BY mentions DESC LIMIT 10`,
          { id },
        )
      : undefined;
    return { ...self, edges, documents: docs };
  },
});

// ---------------------------------------------------------------- findConnection
export const findConnection = createTool({
  id: 'findConnection',
  description:
    'Find the shortest path between two entities through the domain graph (ownership, dependencies, incidents, ' +
    'responders, runbooks). Great for "how is X related to Y" questions.',
  inputSchema: z.object({
    fromId: z.string().describe('Entity id or name'),
    toId: z.string().describe('Entity id or name'),
    maxHops: z.number().int().min(1).max(8).default(6),
  }),
  execute: async ({ fromId: fromRef, toId: toRef, maxHops }) => {
    const from = resolveRef(fromRef);
    if ('error' in from) return from;
    const to = resolveRef(toRef);
    if ('error' in to) return to;
    const [fromId, toId] = [from.id, to.id];
    const rows = read(
      `MATCH p = shortestPath((a:Entity {id: $a})-[*..${maxHops}]-(b:Entity {id: $b}))
       WHERE all(n IN nodes(p) WHERE n:Entity)
       RETURN [n IN nodes(p) | {id: n.id, name: n.name}] AS nodes,
              [r IN relationships(p) | {type: type(r), from: startNode(r).id, to: endNode(r).id}] AS relationships`,
      { a: fromId, b: toId },
    );
    return rows[0] ?? { message: `No path within ${maxHops} hops.` };
  },
});

// ---------------------------------------------------------------- runCypher
export const runCypher = createTool({
  id: 'runCypher',
  description:
    'Run a READ-ONLY Cypher query against the graph (Relate speaks Neo4j-flavoured Cypher). Use for counts, ' +
    'aggregations, multi-hop patterns and filters. Call describeGraph first to learn labels and relationships. ' +
    'Writes are rejected. Results are capped at 50 rows; always RETURN properties, not whole nodes.',
  inputSchema: z.object({
    cypher: z.string().describe('A single read-only Cypher statement'),
    params: z.record(z.string(), z.any()).optional().describe('Query parameters referenced as $name'),
  }),
  execute: async ({ cypher, params }) => {
    try {
      assertReadOnly(cypher, params ?? {});
      const rows = read(cypher, params ?? {});
      return { rows, rowCount: rows.length };
    } catch (err) {
      // Hand the error back to the model so it can fix its query.
      return { error: err instanceof Error ? err.message : String(err) };
    }
  },
});

// ---------------------------------------------------------------- whoIsOnCall
export const whoIsOnCall = createTool({
  id: 'whoIsOnCall',
  description:
    'Who is on call RIGHT NOW for the teams that own the given services, teams or incidents. An incident id ' +
    'expands to its root-cause and impacted services. This is current on-call (ON_CALL_FOR), not past responders.',
  inputSchema: z.object({
    ids: z.array(z.string()).min(1).describe('Service, team or incident ids or names, e.g. ["INC-104"], ["checkout-api"], ["svc-kafka", "svc-oven"] or ["Dough"]'),
  }),
  execute: async ({ ids: refs }) => {
    const resolved = refs.map((r) => ({ ref: r, ...resolveRef(r) }));
    const ids = resolved.flatMap((r) => ('id' in r ? [r.id] : []));
    const unresolved = resolved.flatMap((r) => ('error' in r ? [r.error] : []));
    if (ids.length === 0) return { teams: [], unresolved };
    const rows = read(
      `UNWIND $ids AS id
       MATCH (x:Entity {id: id})
       // An incident expands to every service it touched; anything else stands for itself.
       OPTIONAL MATCH (x:Incident)-[:ROOT_CAUSE|IMPACTED]->(svc:Service)
       WITH CASE WHEN svc IS NULL THEN x ELSE svc END AS e
       OPTIONAL MATCH (e)-[:OWNED_BY]->(owner:Team)
       WITH e, coalesce(owner, CASE WHEN e:Team THEN e END) AS t
       WHERE t IS NOT NULL
       OPTIONAL MATCH (p:Person)-[:ON_CALL_FOR]->(t)
       RETURN t.name AS team, t.channel AS channel, collect(DISTINCT e.name) AS forEntities,
              collect(DISTINCT {name: p.name, role: p.role}) AS onCall
       ORDER BY team`,
      { ids },
    );
    return unresolved.length ? { teams: rows, unresolved } : { teams: rows };
  },
});

/** All graph tools, keyed the way Mastra's `tools` option expects. */
export const graphTools = {
  whoIsOnCall,
  describeGraph,
  searchKnowledge,
  findEntities,
  exploreNeighborhood,
  findConnection,
  runCypher,
};
