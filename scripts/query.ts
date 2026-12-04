/**
 * Run Cypher against the graph from the terminal (read-only) — no CLI install needed.
 *
 *   npm run graph:query -- "MATCH (s:Service)-[:OWNED_BY]->(t:Team) RETURN t.name, collect(s.name)"
 *
 * Prefer the native shell? `relate query -d data/orbital.rl --read-only`
 */
import '../src/env';
import { read } from '../src/graph/db';

const cypher =
  process.argv.slice(2).join(' ').trim() ||
  `MATCH (i:Incident)-[:ROOT_CAUSE]->(s:Service)-[:OWNED_BY]->(t:Team)
   RETURN i.id AS incident, i.severity AS sev, s.name AS rootCause, t.name AS team ORDER BY incident`;

console.log(cypher, '\n');
console.table(read(cypher, {}, 1000));
