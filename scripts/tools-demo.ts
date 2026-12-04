/**
 * Call every graph tool directly — no LLM, no API key, no Dapr.
 * Handy for checking the graph and for iterating on a new tool.
 *
 *   npm run tools:demo
 */
import '../src/env';
import { graphTools } from '../src/tools/graph-tools';

type AnyTool = { id: string; execute?: (input: never, ctx: never) => Promise<unknown> };

async function call(tool: AnyTool, input: Record<string, unknown>) {
  console.log(`\n━━ ${tool.id}(${JSON.stringify(input)})`);
  const out = await tool.execute!(input as never, {} as never);
  console.dir(out, { depth: 6, maxArrayLength: 8, maxStringLength: 220 });
}

const t = graphTools as unknown as Record<string, AnyTool>;

await call(t['describeGraph']!, {});
await call(t['searchKnowledge']!, { query: 'orders stuck preparing, kafka rebalance', k: 3 });
await call(t['findEntities']!, { query: 'payments', k: 5 });
await call(t['exploreNeighborhood']!, { id: 'svc-kafka', includeDocs: true, limit: 40 });
await call(t['findConnection']!, { fromId: 'p-ivan', toId: 'svc-kafka', maxHops: 6 });
await call(t['runCypher']!, {
  cypher: `MATCH (i:Incident)-[:ROOT_CAUSE]->(s:Service)-[:OWNED_BY]->(t:Team)
           RETURN t.name AS team, count(i) AS incidents, collect(i.id) AS ids ORDER BY incidents DESC`,
});
await call(t['runCypher']!, { cypher: `CREATE (:Hacker {name: 'nope'})` }); // rejected: read-only
