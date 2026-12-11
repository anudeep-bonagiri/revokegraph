"""Build data/orbital.rl from data/seed/entities.json + data/docs/**.md

    uv run graph-build

The result is a two-layer graph, the classic GraphRAG shape:

  Domain graph   (:Team)<-[:OWNED_BY]-(:Service)-[:DEPENDS_ON]->(:Service)
                 (:Person)-[:MEMBER_OF|ON_CALL_FOR]->(:Team)
                 (:Incident)-[:ROOT_CAUSE|IMPACTED]->(:Service)
                 (:Person)-[:RESPONDED_TO]->(:Incident)-[:USED_RUNBOOK]->(:Runbook)-[:APPLIES_TO]->(:Service)

  Lexical graph  (:Document)-[:HAS_CHUNK]->(:Chunk)-[:MENTIONS]->(any :Entity)
                 (:Document)-[:ABOUT]->(:Incident|:Runbook)

Every domain node also carries the :Entity label plus `id` and `name`, so tools
can treat them uniformly. Retrieval is full-text (no embeddings). Entity
linking is plain string matching; swapping it for LLM extraction, or adding
embeddings + a vector index, are good hackathon riffs.
"""

import datetime as dt
import json
import os
import re
import shutil
from pathlib import Path

import relate

OUT = Path(os.environ.get("GRAPH_PATH", "data/orbital.rl")).resolve()
SEED = Path("data/seed/entities.json").resolve()
DOCS = Path("data/docs").resolve()


def parse_doc(file: Path) -> dict:
    """Tiny frontmatter parser (`key: value`, `key: "quoted"`, `key: [a, b]`);
    one chunk per "## " section."""
    raw = file.read_text()
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", raw, re.S)
    fm: dict = {}
    body = m[2] if m else raw
    for line in (m[1] if m else "").split("\n"):
        kv = re.match(r"^(\w+):\s*(.*)$", line)
        if not kv:
            continue
        val = kv[2].strip()
        fm[kv[1]] = (
            [s.strip() for s in val[1:-1].split(",") if s.strip()]
            if val.startswith("[")
            else re.sub(r'^"(.*)"$', r"\1", val)
        )
    chunks = []
    for sec in (s.strip() for s in re.split(r"^## ", body, flags=re.M)):
        if not sec:
            continue
        heading, _, rest = sec.partition("\n")
        if rest.strip():
            chunks.append({"heading": re.sub(r"^#+\s*", "", heading).strip(), "text": rest.strip()})
    did = fm.get("id") or file.stem
    return {
        "id": did,
        "title": fm.get("title") or did,
        "kind": fm.get("kind") or "note",
        "date": fm.get("date"),
        "about": fm.get("about") or [],
        "chunks": chunks,
    }


def main() -> None:
    seed = json.loads(SEED.read_text())
    docs = [parse_doc(p) for p in sorted(DOCS.rglob("*.md"))]
    # The graph is one file (plus sidecar files), not a directory: remove it so a
    # rebuild starts empty instead of appending to the old graph.
    if OUT.is_dir():
        shutil.rmtree(OUT, ignore_errors=True)
    else:
        for old in OUT.parent.glob(OUT.name + "*"):
            old.unlink()
    db = relate.Database(str(OUT))
    q = db.execute

    # --- domain graph
    q("UNWIND $rows AS r CREATE (:Entity:Team {id: r.id, name: r.name, description: r.description, channel: r.channel})",
      {"rows": seed["teams"]})
    q("UNWIND $rows AS r CREATE (:Entity:Person {id: r.id, name: r.name, role: r.role})", {"rows": seed["people"]})
    q("""UNWIND $rows AS r
         MATCH (p:Person {id: r.id}), (t:Team {id: r.team})
         CREATE (p)-[:MEMBER_OF]->(t)
         FOREACH (_ IN CASE WHEN r.onCall THEN [1] ELSE [] END | CREATE (p)-[:ON_CALL_FOR]->(t))""",
      {"rows": seed["people"]})
    q("""UNWIND $rows AS r
         MATCH (t:Team {id: r.team})
         CREATE (:Entity:Service {id: r.id, name: r.name, tier: r.tier, language: r.language, description: r.description})-[:OWNED_BY]->(t)""",
      {"rows": seed["services"]})
    q("""UNWIND $rows AS r
         MATCH (a:Service {id: r[0]}), (b:Service {id: r[1]})
         CREATE (a)-[:DEPENDS_ON {mode: r[2]}]->(b)""",
      {"rows": seed["dependencies"]})
    q("""UNWIND $rows AS r
         CREATE (rb:Entity:Runbook {id: r.id, name: r.title, title: r.title})
         WITH rb, r UNWIND r.services AS sid
         MATCH (s:Service {id: sid}) CREATE (rb)-[:APPLIES_TO]->(s)""",
      {"rows": seed["runbooks"]})
    q("""UNWIND $rows AS r
         MATCH (root:Service {id: r.rootCause})
         CREATE (i:Entity:Incident {id: r.id, name: r.id + ': ' + r.title, title: r.title, severity: r.severity,
                                    date: date(r.date), durationMin: r.durationMin})-[:ROOT_CAUSE]->(root)
         WITH i, r
         CALL (i, r) { UNWIND r.impacted AS sid MATCH (s:Service {id: sid}) CREATE (i)-[:IMPACTED]->(s) }
         CALL (i, r) { UNWIND r.responders AS pr MATCH (p:Person {id: pr[0]}) CREATE (p)-[:RESPONDED_TO {role: pr[1]}]->(i) }
         CALL (i, r) { UNWIND r.runbooks AS rid MATCH (rb:Runbook {id: rid}) CREATE (i)-[:USED_RUNBOOK]->(rb) }""",
      {"rows": seed["incidents"]})

    # --- access graph (RevokeGraph): who can reach which credential
    #   (:Person)-[:HAS_ROLE]->(:Role)-[:INCLUDES*]->(:Role)-[:CAN_READ]->(:SharedKey)
    #   (:Service)-[:USES_KEY]->(:SharedKey)-[:UNLOCKS]->(:DataAsset)
    #   (:Credential)-[:BELONGS_TO]->(:Person)-[:REPORTS_TO]->(:Person)
    acc = seed.get("access", {})
    q("UNWIND $rows AS r CREATE (:Entity:Role {id: r.id, name: r.name, description: r.description})",
      {"rows": acc.get("roles", [])})
    q("""UNWIND $rows AS r
         MATCH (a:Role {id: r[0]}), (b:Role {id: r[1]})
         CREATE (a)-[:INCLUDES]->(b)""",
      {"rows": acc.get("roleIncludes", [])})
    q("""UNWIND $rows AS r
         MATCH (p:Person {id: r[0]}), (ro:Role {id: r[1]})
         CREATE (p)-[:HAS_ROLE]->(ro)""",
      {"rows": acc.get("roleMembers", [])})
    q("""UNWIND $rows AS r
         MATCH (a:Person {id: r[0]}), (b:Person {id: r[1]})
         CREATE (a)-[:REPORTS_TO]->(b)""",
      {"rows": acc.get("reportsTo", [])})
    q("""UNWIND $rows AS r
         MATCH (p:Person {id: r.owner})
         CREATE (:Entity:Credential {id: r.id, name: r.name, kind: r.kind})-[:BELONGS_TO]->(p)""",
      {"rows": acc.get("personalCredentials", [])})
    q("""UNWIND $rows AS r
         CREATE (:Entity:DataAsset {id: r.id, name: r.name, description: r.description, sensitivity: r.sensitivity})""",
      {"rows": acc.get("dataAssets", [])})
    q("""UNWIND $rows AS r
         CREATE (k:Entity:SharedKey {id: r.id, name: r.name, description: r.description})
         WITH k, r
         CALL (k, r) { UNWIND r.grantedTo AS rid MATCH (ro:Role {id: rid}) CREATE (ro)-[:CAN_READ]->(k) }
         CALL (k, r) { UNWIND r.usedBy AS sid MATCH (s:Service {id: sid}) CREATE (s)-[:USES_KEY]->(k) }
         CALL (k, r) { UNWIND r.unlocks AS aid MATCH (a:DataAsset {id: aid}) CREATE (k)-[:UNLOCKS]->(a) }""",
      {"rows": acc.get("sharedKeys", [])})

    # --- lexical graph
    chunks = [{"doc": d, "seq": i, **ch} for d in docs for i, ch in enumerate(d["chunks"])]
    q("UNWIND $rows AS r CREATE (:Document {id: r.id, name: r.title, title: r.title, kind: r.kind, date: r.date})",
      {"rows": [{k: d[k] for k in ("id", "title", "kind", "date")} for d in docs]})
    q("""UNWIND $rows AS r
         MATCH (d:Document {id: r.doc}), (e:Entity {id: r.about})
         CREATE (d)-[:ABOUT]->(e)""",
      {"rows": [{"doc": d["id"], "about": a} for d in docs for a in d["about"]]})
    q("""UNWIND $rows AS r
         MATCH (d:Document {id: r.doc})
         CREATE (d)-[:HAS_CHUNK]->(:Chunk {id: r.id, seq: r.seq, heading: r.heading, text: r.text})""",
      {"rows": [{"doc": c["doc"]["id"], "id": f"{c['doc']['id']}#{c['seq']}", "seq": c["seq"],
                 "heading": c["heading"], "text": c["text"]} for c in chunks]})

    # --- entity linking (naive): an entity is mentioned if its name appears verbatim.
    entities = q("MATCH (e:Entity) RETURN e.id AS id, e.name AS name, labels(e) AS labels").data
    aliases = []
    for e in entities:
        if "Incident" in e["labels"]:
            aliases.append((e["id"], e["id"]))  # "INC-104"
        elif "Runbook" in e["labels"]:
            aliases.append((e["id"], f'"{e["name"]}"'))  # quoted titles
        else:
            aliases.append((e["id"], e["name"]))
    mentions = [
        {"chunk": f"{c['doc']['id']}#{c['seq']}", "entity": eid}
        for c in chunks
        for eid, alias in aliases
        if re.search(rf"(^|[^\w-]){re.escape(alias)}([^\w-]|$)", f"{c['heading']}\n{c['text']}")
    ]
    q("""UNWIND $rows AS r
         MATCH (c:Chunk {id: r.chunk}), (e:Entity {id: r.entity})
         MERGE (c)-[:MENTIONS]->(e)""",
      {"rows": mentions})

    # --- indexes
    q("CREATE FULLTEXT INDEX chunk_text FOR (c:Chunk) ON EACH [c.heading, c.text]")
    q("CREATE FULLTEXT INDEX entity_text FOR (e:Entity) ON EACH [e.name, e.description, e.title]")
    q("CREATE (:Meta {builtAt: $t})", {"t": dt.datetime.now(dt.timezone.utc).isoformat()})
    db.close()

    db = relate.Database(str(OUT), read_only=True)
    print(f"Built {OUT}")
    for r in db.execute("MATCH (n) UNWIND labels(n) AS l RETURN l AS label, count(*) AS n ORDER BY label").data:
        print(f"  {r['label']:<10} {r['n']}")
    for r in db.execute("MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS n ORDER BY type").data:
        print(f"  {r['type']:<13} {r['n']}")


if __name__ == "__main__":
    main()
