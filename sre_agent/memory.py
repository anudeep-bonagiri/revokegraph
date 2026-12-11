"""Incident memory in the graph: what was done, as edges.

The agent's question tools read `data/orbital.rl` read-only (db.py). Incident
memory lives in a second, WRITABLE copy of that graph, so the map of who can
reach what and the record of what has been done about it can be queried
together:

    (:Person)-[:COMPROMISED_IN]->(:SecurityIncident)
    (:Credential)-[:REVOKED_IN]->(:SecurityIncident)
    (:SharedKey)-[:EXPOSED_IN {version}]->(:SecurityIncident)
    (:Person)-[:APPROVED]->(:SecurityIncident)
    (:Service)-[:MOVED_IN {key, version}]->(:SecurityIncident)
    (:SharedKey)-[:ROTATED_IN {from, to}]->(:SecurityIncident)

A pod has no disk that survives a kill, so the copy sits in /dev/shm and every
edge is derived from the key service's record (which is outside the pod).
`sync()` writes whatever the record shows and the graph lacks. It runs on
boot and after each step, so a killed pod comes back with the same edges and
adds the rest as the run finishes.

Relate allows one writable handle, used only from the thread that opened it.
All access goes through one worker thread.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import relate

from . import db, world

log = logging.getLogger("sre_agent.memory")

_exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="relate-memory")
_handle: Any = None
_path: Path | None = None


def _live_path() -> Path:
    base = os.environ.get("MEMORY_DIR") or ("/dev/shm" if os.access("/dev/shm", os.W_OK) else tempfile.gettempdir())
    return Path(base) / f"revokegraph-memory-{os.getpid()}.rl"


def _open() -> Any:
    """Runs on the worker thread: copy the base graph and open the copy writable."""
    global _handle, _path
    if _handle is None:
        _path = _live_path()
        for old in _path.parent.glob(_path.name + "*"):
            old.unlink()
        shutil.copy(db.GRAPH_PATH, _path)
        _handle = relate.Database(str(_path))
        log.info("incident memory graph opened at %s", _path)
    return _handle


def _run(cypher: str, params: dict | None = None) -> list[dict]:
    return _exec.submit(lambda: [db.sanitize(r) for r in _open().execute(cypher, params or {}).data]).result()


def read(cypher: str, params: dict | None = None) -> list[dict]:
    return _run(cypher, params)


def reset() -> None:
    """Forget every incident: start again from a fresh copy of the base graph."""

    def fn() -> None:
        global _handle
        if _handle is not None:
            _handle.close()
            _handle = None
        _open()

    _exec.submit(fn).result()


def sync(doc: dict | None = None) -> int:
    """Write the edges the key service's record implies. Safe to repeat. Returns the edge count."""
    doc = doc or world.snapshot()
    inc = doc.get("incident")
    if not inc:
        return 0
    run, pid = inc["run"], inc["person"]["id"]
    _run(
        """MERGE (i:SecurityIncident {id: $run})
           SET i.name = $name, i.status = $status
           WITH i MATCH (p:Person {id: $pid}) MERGE (p)-[:COMPROMISED_IN]->(i)""",
        {"run": run, "pid": pid, "name": f"Account compromise: {inc['person']['name']}", "status": inc.get("status", "running")},
    )
    for cid, c in doc["credentials"].items():
        if c["owner"] == pid and c["status"] == "REVOKED":
            _run("MATCH (c:Credential {id: $c}), (i:SecurityIncident {id: $run}) MERGE (c)-[:REVOKED_IN]->(i)", {"c": cid, "run": run})
    if any(a["event"] == "rotation approved" and a["run"] == run[-8:] for a in doc["audit"]):
        _run(
            """MATCH (:Person {id: $pid})-[:REPORTS_TO]->(m:Person), (i:SecurityIncident {id: $run})
               MERGE (m)-[:APPROVED]->(i)""",
            {"pid": pid, "run": run},
        )
    for kid, k in doc["keys"].items():
        versions = list(k["versions"])
        exposed = [v for v in versions if k["versions"][v]["status"] in ("COMPROMISED", "RETIRED")]
        if not exposed:
            continue
        _run(
            "MATCH (k:SharedKey {id: $k}), (i:SecurityIncident {id: $run}) MERGE (k)-[r:EXPOSED_IN]->(i) SET r.version = $v",
            {"k": kid, "run": run, "v": exposed[0]},
        )
        live = [v for v in versions if k["versions"][v]["status"] == "ACTIVE"]
        for sid, s in doc["services"].items():
            if kid in s["keys"] and s["keys"][kid] not in exposed and s["verified"].get(kid) == s["keys"][kid]:
                _run(
                    """MATCH (s:Service {id: $s}), (i:SecurityIncident {id: $run})
                       MERGE (s)-[r:MOVED_IN {key: $k}]->(i) SET r.version = $v""",
                    {"s": sid, "run": run, "k": kid, "v": s["keys"][kid]},
                )
        if live and k["versions"][exposed[0]]["status"] == "RETIRED":
            _run(
                """MATCH (k:SharedKey {id: $k}), (i:SecurityIncident {id: $run})
                   MERGE (k)-[r:ROTATED_IN]->(i) SET r.from = $old, r.to = $new""",
                {"k": kid, "run": run, "old": exposed[0], "new": live[-1]},
            )
    return _run("MATCH ()-[r]->(:SecurityIncident {id: $run}) RETURN count(r) AS n", {"run": run})[0]["n"]


def still_reachable(person_id: str, run: str) -> dict[str, list[str]]:
    """One traversal over the map and the memory together: what this person could
    reach that this incident has not dealt with yet."""
    keys = _run(
        """MATCH (p:Person {id: $pid})-[:HAS_ROLE]->(:Role)-[:INCLUDES*0..3]->(:Role)-[:CAN_READ]->(k:SharedKey)
           WHERE NOT (k)-[:ROTATED_IN]->(:SecurityIncident {id: $run})
           RETURN DISTINCT k.name AS name ORDER BY name""",
        {"pid": person_id, "run": run},
    )
    creds = _run(
        """MATCH (c:Credential)-[:BELONGS_TO]->(:Person {id: $pid})
           WHERE NOT (c)-[:REVOKED_IN]->(:SecurityIncident {id: $run})
           RETURN c.name AS name ORDER BY name""",
        {"pid": person_id, "run": run},
    )
    return {"keys": [r["name"] for r in keys], "credentials": [r["name"] for r in creds]}


def edges(run: str) -> list[dict]:
    return _run(
        """MATCH (x)-[r]->(:SecurityIncident {id: $run})
           RETURN type(r) AS edge, count(*) AS n, collect(x.name) AS who ORDER BY edge""",
        {"run": run},
    )


def graph_section(doc: dict, person_id: str, run: str) -> str:
    """The graph's view of the incident, for the report. Never fails the report."""
    try:
        n = sync(doc)
        left = still_reachable(person_id, run)
        rows = edges(run)
    except Exception as e:  # memory is a view of the record, not the record
        log.warning("incident memory graph unavailable: %s", e)
        return "_Graph memory unavailable for this report; the key service record above is the source._"
    lines = [
        f"**In the graph (Relate), rebuilt from the key service's record on every boot: {n} edges for this incident**",
        "",
        "| Edge to the incident | Count | From |",
        "|---|---|---|",
    ]
    lines += [f"| {r['edge']} | {r['n']} | {', '.join(r['who'])} |" for r in rows]
    lines += [
        "",
        "Graph query, map and memory together: shared keys this person could read that are not rotated yet: "
        + (", ".join(left["keys"]) or "none")
        + ". Personal credentials not revoked yet: "
        + (", ".join(left["credentials"]) or "none")
        + ".",
    ]
    return "\n".join(lines)
