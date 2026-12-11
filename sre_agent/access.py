"""Access questions answered from the graph: who can reach which credential.

Plain, tested Cypher. The model never writes these queries; it calls
`exposure_map` and reasons over the result.
"""

from __future__ import annotations

from typing import Any

from .db import read

SENSITIVITY = {"critical": 3, "high": 2, "medium": 1}


def find_person(text: str) -> dict[str, str] | None:
    """The person an alert is about: an id, a full name or a first name in the text."""
    low = text.lower()
    people = read("MATCH (p:Person) RETURN p.id AS id, p.name AS name")
    for p in people:
        if p["id"].lower() in low or p["name"].lower() in low:
            return p
    for p in people:
        if p["name"].split()[0].lower() in low.replace(",", " ").replace(".", " ").split():
            return p
    return None


def exposure(person_id: str) -> dict[str, Any]:
    """Everything one person could reach: their own credentials, and every shared
    key readable through their roles (including roles those roles include), with
    the services that use each key and what the key unlocks."""
    who = read(
        """MATCH (p:Person {id: $pid}) OPTIONAL MATCH (p)-[:MEMBER_OF]->(t:Team)
           OPTIONAL MATCH (p)-[:REPORTS_TO]->(m:Person)
           RETURN p.id AS id, p.name AS name, p.role AS role, t.name AS team, m.id AS manager_id, m.name AS manager""",
        {"pid": person_id},
    )
    if not who:
        raise ValueError(f"no person {person_id} in the graph")
    personal = read(
        "MATCH (c:Credential)-[:BELONGS_TO]->(:Person {id: $pid}) RETURN c.id AS id, c.name AS name, c.kind AS kind ORDER BY c.id",
        {"pid": person_id},
    )
    keys = read(
        """MATCH (p:Person {id: $pid})-[:HAS_ROLE]->(r0:Role)-[:INCLUDES*0..3]->(r:Role)-[:CAN_READ]->(k:SharedKey)
           RETURN k.id AS id, k.name AS name, k.description AS description,
                  collect(DISTINCT r0.name) AS roles, collect(DISTINCT r.name) AS via
           ORDER BY k.id""",
        {"pid": person_id},
    )
    for k in keys:
        k["unlocks"] = read(
            "MATCH (:SharedKey {id: $k})-[:UNLOCKS]->(a:DataAsset) RETURN a.name AS name, a.sensitivity AS sensitivity, a.description AS description",
            {"k": k["id"]},
        )
        services = read(
            """MATCH (s:Service)-[:USES_KEY]->(:SharedKey {id: $k})
               OPTIONAL MATCH (s)-[:OWNED_BY]->(t:Team)
               OPTIONAL MATCH (d:Service)-[:DEPENDS_ON*1..2]->(s)
               RETURN s.id AS id, s.name AS name, s.tier AS tier, t.id AS team_id, t.name AS team,
                      count(DISTINCT d) AS dependents
               ORDER BY s.tier DESC, s.name""",
            {"k": k["id"]},
        )
        for s in services:
            oc = read(
                "MATCH (p:Person)-[:ON_CALL_FOR]->(:Team {id: $t}) RETURN p.name AS name", {"t": s.pop("team_id")}
            )
            s["on_call"] = oc[0]["name"] if oc else None
        # Lowest tier first: the least critical service is the canary for the new key.
        k["services"] = services
        k["damage"] = max((SENSITIVITY.get(a["sensitivity"], 0) for a in k["unlocks"]), default=0)
        k["outage_risk"] = sum((3 if s["tier"] == 1 else 1) + s["dependents"] for s in services)
    keys.sort(key=lambda k: (-k["damage"], k["outage_risk"], k["id"]))
    p = who[0]
    return {
        "person": {"id": p["id"], "name": p["name"], "role": p["role"], "team": p["team"]},
        "manager": {"id": p["manager_id"], "name": p["manager"]} if p["manager_id"] else None,
        "personal": personal,
        "keys": keys,
    }
