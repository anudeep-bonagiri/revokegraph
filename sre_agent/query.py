"""Run read-only Cypher against the graph from the terminal.

    uv run graph-query "MATCH (s:Service)-[:OWNED_BY]->(t:Team) RETURN t.name, collect(s.name)"

Prefer the native shell? `relate query -d data/orbital.rl --read-only`
"""

import json
import sys

from .db import read

DEFAULT = """MATCH (i:Incident)-[:ROOT_CAUSE]->(s:Service)-[:OWNED_BY]->(t:Team)
RETURN i.id AS incident, i.severity AS sev, s.name AS rootCause, t.name AS team ORDER BY incident"""


def main() -> None:
    cypher = " ".join(sys.argv[1:]).strip() or DEFAULT
    print(cypher, "\n")
    for row in read(cypher, limit=1000):
        print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
