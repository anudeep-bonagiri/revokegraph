"""Call every graph tool directly: no LLM, no API key, no Dapr.
Handy for checking the graph and for iterating on a new tool.

    uv run tools-demo
"""

import json

from . import tools as t


def call(tool, **kwargs) -> None:
    print(f"\n━━ {tool.name}({json.dumps(kwargs)})")
    out = json.loads(tool.run(**kwargs))
    print(json.dumps(out, indent=2, ensure_ascii=False)[:1500])


def main() -> None:
    call(t.describe_graph)
    call(t.search_knowledge, query="orders stuck preparing, kafka rebalance", k=3)
    call(t.find_entities, query="payments", k=5)
    call(t.explore_neighborhood, id="svc-kafka", include_docs=True)
    call(t.find_connection, from_id="p-ivan", to_id="svc-kafka")
    call(t.who_is_on_call, ids=["INC-104"])
    call(
        t.run_cypher,
        cypher="""MATCH (i:Incident)-[:ROOT_CAUSE]->(s:Service)-[:OWNED_BY]->(t:Team)
                  RETURN t.name AS team, count(i) AS incidents, collect(i.id) AS ids ORDER BY incidents DESC""",
    )
    call(t.run_cypher, cypher="CREATE (:Hacker {name: 'nope'})")  # rejected: read-only


if __name__ == "__main__":
    main()
