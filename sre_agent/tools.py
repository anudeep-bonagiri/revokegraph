"""GraphRAG tools for the CrewAI agent, backed by the read-only Relate graph.

Retrieval pattern ("local search"):
  1. search_knowledge     full-text search over text chunks, returning each hit
                          WITH the entities it mentions
  2. explore_neighborhood / find_connection: walk the domain graph from those
                          entities to pull in structure the text never states
  3. run_cypher           escape hatch for precise questions (counts, paths,
                          aggregations), guarded to read-only

Add your own: a tool is a parameterised Cypher query in a @tool function. The
docstring is what the model reads. Give every optional argument a Python
default: the durable runner calls the function with exactly the model's
arguments. Keep outputs small; they go into the model's context and into a
Dapr workflow checkpoint. Tools return JSON strings.
"""


import json
import logging
import re
from typing import Any, Literal, Optional

from crewai.tools import tool

from . import access
from .db import assert_read_only, read

log = logging.getLogger("sre_agent.tools")


def _json(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def _ft_query(text: str) -> str:
    """Free text -> safe full-text query (implicit OR of words, no operators)."""
    words = re.sub(r"[^\w]+", " ", text.lower()).replace("_", " ").strip()
    return words or "*"


def _resolve_ref(ref: str) -> dict[str, str]:
    """Resolve an id ("svc-checkout") OR a name ("checkout-api", "Ada Okafor",
    "Crust") to an entity id. Weaker models often pass names; failing on that
    made them give up. Unknown refs come back with suggestions so the model can retry."""
    hit = read(
        """MATCH (e:Entity) WHERE e.id = $r OR toLower(e.name) = toLower($r) OR toLower(e.title) = toLower($r)
           RETURN e.id AS id LIMIT 1""",
        {"r": ref.strip()},
    )
    if hit:
        return {"id": hit[0]["id"]}
    suggestions = read(
        """MATCH (e:Entity) SEARCH e IN (FULLTEXT INDEX entity_text FOR $q LIMIT 5) SCORE AS score
           RETURN e.id AS id, e.name AS name""",
        {"q": _ft_query(ref)},
    )
    hint = (
        " Did you mean: " + ", ".join(f"{s['name']} ({s['id']})" for s in suggestions) + "?"
        if suggestions
        else " Use find_entities to look it up."
    )
    return {"error": f'No entity matches "{ref}".{hint}'}


@tool
def describe_graph() -> str:
    """Describe the knowledge graph: node labels with counts, relationship patterns, and example
    property keys. Call this first if you are unsure what is in the graph or before writing Cypher."""
    labels = read(
        """MATCH (n) UNWIND labels(n) AS label WITH label, count(*) AS count, collect(n)[0] AS sample
           RETURN label, count, [k IN keys(sample) WHERE k <> 'embedding'] AS properties ORDER BY label"""
    )
    patterns = read(
        """MATCH (a)-[r]->(b)
           WITH [x IN labels(a) WHERE x <> 'Entity'][0] AS from, type(r) AS rel, [x IN labels(b) WHERE x <> 'Entity'][0] AS to
           RETURN from, rel, to, count(*) AS count ORDER BY rel, from, to""",
        limit=200,
    )
    return _json(
        {
            "labels": labels,
            "patterns": patterns,
            "notes": [
                "Every domain node (Team, Person, Service, Incident, Runbook) also has the :Entity label and `id` + `name` properties.",
                "Text lives in (:Document)-[:HAS_CHUNK]->(:Chunk {text}); chunks link to entities via [:MENTIONS].",
                'Incident.date is a Cypher DATE; compare with date("2026-10-01").',
            ],
        }
    )


@tool
def search_knowledge(query: str, k: int = 5) -> str:
    """Search postmortems, runbooks and architecture docs (full-text search over text chunks).
    Each hit includes the entities (services, people, teams, incidents, runbooks) it mentions:
    use their ids with explore_neighborhood to follow the graph. k = how many chunks (1-10)."""
    k = max(1, min(int(k), 10))
    rows = read(
        f"""MATCH (c:Chunk) SEARCH c IN (FULLTEXT INDEX chunk_text FOR $q LIMIT {k}) SCORE AS score
            MATCH (d:Document)-[:HAS_CHUNK]->(c)
            OPTIONAL MATCH (c)-[:MENTIONS]->(e:Entity)
            WITH d, c, score, collect(DISTINCT {{id: e.id, name: e.name, type: [x IN labels(e) WHERE x <> 'Entity'][0]}}) AS mentions
            RETURN c.id AS chunkId, d.title AS document, d.kind AS kind, c.heading AS section, c.text AS text,
                   round(score * 10000) / 10000 AS score, [m IN mentions WHERE m.id IS NOT NULL] AS mentions
            ORDER BY score DESC""",
        {"q": _ft_query(query)},
    )
    log.info("search_knowledge q=%r hits=%d", query, len(rows))
    return _json({"hits": rows})


@tool
def find_entities(
    query: str,
    type: Optional[Literal["Service", "Team", "Person", "Incident", "Runbook"]] = None,
    k: int = 8,
) -> str:
    """Find services, teams, people, incidents or runbooks by (fuzzy) name or description, e.g.
    "checkout", "Ada", "kafka lag". Optionally restrict to one type. Returns ids to use with other tools."""
    rows = read(
        """MATCH (e:Entity) SEARCH e IN (FULLTEXT INDEX entity_text FOR $q LIMIT 50) SCORE AS score
           WITH e, score, [x IN labels(e) WHERE x <> 'Entity'][0] AS type
           WHERE $type IS NULL OR type = $type
           RETURN e.id AS id, e.name AS name, type, e.description AS description, score
           ORDER BY score DESC LIMIT $k""",
        {"q": _ft_query(query), "type": type, "k": max(1, min(int(k), 20))},
    )
    return _json({"entities": rows})


@tool
def explore_neighborhood(id: str, include_docs: bool = False, limit: int = 40) -> str:
    """Show everything directly connected to an entity: owners, dependencies, dependents, incidents,
    responders, runbooks, on-call people. `id` is an entity id or name, e.g. "svc-checkout" or
    "checkout-api", "team-crust" or "Crust", "Ada Okafor", "INC-104". Set include_docs to also list
    documents that mention it."""
    resolved = _resolve_ref(id)
    if "error" in resolved:
        return _json(resolved)
    eid = resolved["id"]
    self_rows = read(
        "MATCH (n:Entity {id: $id}) RETURN n AS entity, [x IN labels(n) WHERE x <> 'Entity'][0] AS type",
        {"id": eid},
    )
    if not self_rows:
        return _json({"error": f'No entity with id "{eid}". Use find_entities to look it up.'})
    edges = read(
        """MATCH (n:Entity {id: $id})-[r]-(m:Entity)
           RETURN CASE WHEN startNode(r) = n THEN 'out' ELSE 'in' END AS direction, type(r) AS rel,
                  properties(r) AS relProps, m.id AS id, m.name AS name, [x IN labels(m) WHERE x <> 'Entity'][0] AS type
           ORDER BY rel, name LIMIT $limit""",
        {"id": eid, "limit": max(1, min(int(limit), 100))},
        limit=100,
    )
    out: dict[str, Any] = {**self_rows[0], "edges": edges}
    if include_docs:
        out["documents"] = read(
            """MATCH (n:Entity {id: $id})<-[:MENTIONS]-(:Chunk)<-[:HAS_CHUNK]-(d:Document)
               RETURN d.title AS document, d.kind AS kind, count(*) AS mentions ORDER BY mentions DESC LIMIT 10""",
            {"id": eid},
        )
    return _json(out)


@tool
def find_connection(from_id: str, to_id: str, max_hops: int = 6) -> str:
    """Find the shortest path between two entities (ids or names) through the domain graph
    (ownership, dependencies, incidents, responders, runbooks). Great for "how is X related to Y"."""
    a, b = _resolve_ref(from_id), _resolve_ref(to_id)
    for r in (a, b):
        if "error" in r:
            return _json(r)
    hops = max(1, min(int(max_hops), 8))
    rows = read(
        f"""MATCH p = shortestPath((a:Entity {{id: $a}})-[*..{hops}]-(b:Entity {{id: $b}}))
            WHERE all(n IN nodes(p) WHERE n:Entity)
            RETURN [n IN nodes(p) | {{id: n.id, name: n.name}}] AS nodes,
                   [r IN relationships(p) | {{type: type(r), from: startNode(r).id, to: endNode(r).id}}] AS relationships""",
        {"a": a["id"], "b": b["id"]},
    )
    return _json(rows[0] if rows else {"message": f"No path within {hops} hops."})


@tool
def run_cypher(cypher: str, params: Optional[dict[str, Any]] = None) -> str:
    """Run a READ-ONLY Cypher query against the graph (Relate speaks Neo4j-flavoured Cypher). Use for
    counts, aggregations, multi-hop patterns and filters. Call describe_graph first to learn labels and
    relationships. Writes are rejected. Results are capped at 50 rows; always RETURN properties, not
    whole nodes. `params` are query parameters referenced as $name."""
    try:
        assert_read_only(cypher, params or {})
        rows = read(cypher, params or {})
        return _json({"rows": rows, "rowCount": len(rows)})
    except Exception as e:  # hand the error back so the model can fix its query
        return _json({"error": str(e)})


@tool
def who_is_on_call(ids: list[str]) -> str:
    """Who is on call RIGHT NOW for the teams that own the given services, teams or incidents.
    `ids` are ids or names, e.g. ["INC-104"], ["checkout-api"], ["svc-kafka", "svc-oven"] or ["Dough"].
    An incident id expands to its root-cause and impacted services. This is current on-call
    (ON_CALL_FOR), not past responders."""
    resolved = [_resolve_ref(r) for r in (ids if isinstance(ids, list) else [ids])]
    found = [r["id"] for r in resolved if "id" in r]
    unresolved = [r["error"] for r in resolved if "error" in r]
    rows = (
        read(
            """UNWIND $ids AS id
               MATCH (x:Entity {id: id})
               OPTIONAL MATCH (x:Incident)-[:ROOT_CAUSE|IMPACTED]->(svc:Service)
               WITH CASE WHEN svc IS NULL THEN x ELSE svc END AS e
               OPTIONAL MATCH (e)-[:OWNED_BY]->(owner:Team)
               WITH e, coalesce(owner, CASE WHEN e:Team THEN e END) AS t
               WHERE t IS NOT NULL
               OPTIONAL MATCH (p:Person)-[:ON_CALL_FOR]->(t)
               RETURN t.name AS team, t.channel AS channel, collect(DISTINCT e.name) AS forEntities,
                      collect(DISTINCT {name: p.name, role: p.role}) AS onCall
               ORDER BY team""",
            {"ids": found},
        )
        if found
        else []
    )
    return _json({"teams": rows, **({"unresolved": unresolved} if unresolved else {})})


@tool
def blast_radius(service: str, max_hops: int = 3) -> str:
    """What breaks if a service goes down: every service that depends on it directly OR indirectly
    (through other services), with how many hops away it is, the dependency chain, the owning team and
    who is on call, plus past incidents involving the service. Use for "what breaks / what is affected /
    blast radius / impact if X fails" questions. `service` is an id or name, e.g. "redis-sessions"."""
    ref = _resolve_ref(service)
    if "error" in ref:
        return _json(ref)
    target = read("MATCH (s:Service {id: $id}) RETURN s.id AS id, s.name AS name", {"id": ref["id"]})
    if not target:
        return _json({"error": f'"{service}" is not a service. Use find_entities to find one.'})
    hops = max(1, min(int(max_hops), 6))
    # Variable-length traversal against the DEPENDS_ON direction: everything
    # that reaches the target, keeping the shortest chain for each dependent.
    affected = read(
        f"""MATCH p = (up:Service)-[:DEPENDS_ON*1..{hops}]->(s:Service {{id: $id}})
            WITH up, p ORDER BY length(p)
            WITH up, collect(p)[0] AS p
            OPTIONAL MATCH (up)-[:OWNED_BY]->(t:Team)
            OPTIONAL MATCH (oc:Person)-[:ON_CALL_FOR]->(t)
            RETURN up.name AS service, up.tier AS tier, length(p) AS hops,
                   [n IN nodes(p) | n.name] AS chain,
                   [r IN relationships(p) | r.mode] AS modes,
                   t.name AS team, collect(DISTINCT oc.name) AS onCall
            ORDER BY hops, tier, service""",
        {"id": ref["id"]},
    )
    incidents = read(
        """MATCH (i:Incident)-[r:ROOT_CAUSE|IMPACTED]->(:Service {id: $id})
           RETURN i.id AS id, i.title AS title, i.severity AS severity, i.date AS date,
                  CASE type(r) WHEN 'ROOT_CAUSE' THEN 'root cause' ELSE 'impacted' END AS role
           ORDER BY date DESC""",
        {"id": ref["id"]},
    )
    return _json(
        {
            "service": target[0]["name"],
            "directDependents": [a["service"] for a in affected if a["hops"] == 1],
            "indirectDependents": [a["service"] for a in affected if a["hops"] > 1],
            "affected": affected,
            "pastIncidents": incidents,
            "note": 'An async dependency (mode "async", e.g. via an event bus) usually degrades with lag '
            "rather than failing immediately. List BOTH direct and indirect dependents in your answer.",
        }
    )


@tool
def exposure_map(person: str) -> str:
    """Everything one person could reach if their account is compromised.

    Returns their own credentials, and every shared production key readable through
    their roles (including roles those roles include). For each key: what it unlocks
    and how sensitive that is, the services that use it with tier, owning team,
    current on-call person and how many other services depend on them, plus two
    scores: `damage` (how bad abuse would be) and `outage_risk` (how risky rotating is).

    Args:
        person: a person id such as "p-bram", or their name.
    """
    hit = access.find_person(person)
    if not hit:
        return _json({"error": f"no person matching {person!r}; try find_entities"})
    return _json(access.exposure(hit["id"]))


GRAPH_TOOLS = [
    exposure_map,
    blast_radius,
    who_is_on_call,
    describe_graph,
    search_knowledge,
    find_entities,
    explore_neighborhood,
    find_connection,
    run_cypher,
]
