# How RevokeGraph works

[Back to the README](../README.md)

## One run, start to finish

In the Nasiko chat:

```
alert: Bram Lindqvist was phished      contain, map the exposure, triage, then wait
approve                                rotate (approve slow adds 8 s between moves)
status                                 the report, read back from the key service and the graph
```

The whole incident is one Dapr workflow on Diagrid Catalyst, `revokegraph.incident`. Simplified
from `sre_agent/revoke.py`:

```python
def incident_workflow(ctx, inp):
    # Phase 1, contain. Plain code, no approval, no model.
    exposure = yield ctx.call_activity("map_exposure", input=person)        # Relate traversal
    ...revoke each personal credential, flag each shared key as compromised...

    # Phase 2, triage and approval. The model only advises on the order.
    child = ctx.call_child_workflow(agent_workflow, input=triage_input, instance_id=triage_id)
    timer = ctx.create_timer(timedelta(seconds=90))
    first = yield when_any([child, timer])           # a dead model call cannot block the incident
    approval = yield ctx.wait_for_external_event("approval", timeout=timedelta(minutes=45))

    # Phase 3, rotate. Plain code, no model. Safe to kill anywhere.
    for k in keys:                                   # order from the model, or the graph's default
        minted = yield _call(ctx, run, "mint", k["id"], f"mint:{k['id']}")
        for s in k["services"]:                      # lowest tier first
            yield _call(ctx, run, "push", s["id"], f"push:{k['id']}:{s['id']}", version=minted["version"])
            check = yield _call(ctx, run, "verify", s["id"], f"verify:{k['id']}:{s['id']}")
            if not check["ok"]: break                # the rest stay on the key that works
        if all_healthy:
            yield _call(ctx, run, "retire", k["id"], f"retire:{k['id']}")
    return (yield ctx.call_activity("final_report", input=done))


def _call(ctx, run, op, target, step, **args):       # every write goes through here
    return ctx.call_activity(
        "key_service",
        input={"op": op, "target": target, "idem": f"{run}:{step}", "run": run, "args": args},
        retry_policy=RETRY,                          # 2 s first retry, x2 backoff, 15 s cap, 6 attempts
    )
```

Design choices that matter for recovery:

- **The model call sits before the risky steps.** After approval nothing needs a model, so a
  killed run finishes by itself with no one in the chat.
- **Every write is one activity with a retry policy.** The simulated key service answers the
  first move of `checkout-api` with a 503 on purpose, so every run exercises it.
- **The approval is a durable wait**, not a polling loop. Killing the pod while it waits changes
  nothing: the new pod comes back still waiting.
- **The old key is retired last, and only if every service passed its check.** The key service
  itself also refuses to retire a key that a service still holds.

## Why a step cannot be applied twice

Diagrid runs a step again when the process died before its result was recorded. That is the
dangerous window: the outside world has changed and the workflow does not know it yet. So every
write carries an idempotency key that is the same on every attempt:

```
<workflow instance id>:<step>:<target>

sre-ses_...-cea65266:push:key-stripe-prod:svc-payments
```

The key service (`sre_agent/world.py`) keeps the first answer for each idempotency key. A repeat
changes nothing, gets the first answer back, and is logged as answered from the record:

```python
def act(op, target, idem, run, **args):            # simplified
    doc = load()                                   # one document, read with its ETag
    if idem in doc["effects"]:
        log(outcome="replayed")
        return {**doc["effects"][idem], "replayed": True}
    result = apply(doc, op, target, args)          # may raise Transient (503) or Refused
    doc["effects"][idem] = result
    save(doc)                                      # first-write-wins on the ETag, retried on conflict
    return {**result, "replayed": False}
```

What each kind of interruption does:

| The kill lands | Diagrid | Key service | Shown by |
|---|---|---|---|
| before the write reached the key service | runs the step again | sees it for the first time, applies it | offline test, 20 kill points |
| after the write was applied, before Diagrid recorded it | runs the step again | same idempotency key, answers from its record | runs 1 to 5 and 7, offline test, 20 kill points |
| and the next worker is on another machine | runs the step again there | same idempotency key, answers from its record | run 7 |
| on the 503, or between the 503 and its retry | retries with backoff | applies it once | offline test, and every run |
| while waiting for approval | keeps the wait | nothing | run 6 |
| during the model's triage call | the 90 s timer wins | nothing | run 6 |
| and no pod comes back | the run waits for a worker | nothing | run 5, 9 min 19 s |

The `status` report is read back from the key service, not from the agent's memory. From run 1:

```
- ✅ stripe_prod: exactly one live key (v2)
- ✅ stripe_prod: 3 of 3 services moved and healthy
- ✅ stripe_prod: exposed key retired
| Step | Target | Requests sent | Applied | Answered from record | Errors |
| push | checkout-api | 2 | 1 | 0 | 503 |
| push | payments-gateway | 2 | 1 | 1 | - |
Applied more than once: 0. Re-sent after a restart and answered from the key service's record: 1. Transient 503s retried with backoff: 1.
```

## How the four tools are used

| Tool | What it does here |
|---|---|
| **Diagrid Catalyst** | Runs `revokegraph.incident` and the agent's triage as a child workflow. Every write is an activity with a retry policy, the 90 s triage limit is a durable timer raced with `when_any`, the approval is `wait_for_external_event`, and the key service keeps its state in Diagrid's key-value store, outside the pod. |
| **Relate by Neo4j** | Holds the permission graph next to the starter's service graph (118 nodes, 362 relationships). One pattern finds every shared key a person could read and every service that uses it. Each finished step is also written as an edge to a `:SecurityIncident` node, so a graph query over the map and the memory answers "what can this person still reach". |
| **CrewAI** | One agent with one judgment: given the exposure map from its `exposure_map` tool, which key to rotate first and why. It only advises on the order. It cannot revoke or rotate anything, and if it does not answer in 90 seconds the workflow carries on with the graph's default order. |
| **Nasiko** | Hosts the agent, routes the model call, shows the trace and cost, and is where the pod gets killed. The report comes back through the same chat. |

## The graph

Added to the starter's graph (`data/seed/entities.json`, `sre_agent/build_graph.py`):

```
(:Person)-[:HAS_ROLE]->(:Role)-[:INCLUDES]->(:Role)-[:CAN_READ]->(:SharedKey)-[:UNLOCKS]->(:DataAsset)
(:Service)-[:USES_KEY]->(:SharedKey)
(:Credential)-[:BELONGS_TO]->(:Person)-[:REPORTS_TO]->(:Person)
```

The exposure query (`sre_agent/access.py`). Bram has no direct grant on either key. Both are
reached through a role that includes another role:

```cypher
MATCH (p:Person {id: $pid})-[:HAS_ROLE]->(r0:Role)-[:INCLUDES*0..3]->(r:Role)-[:CAN_READ]->(k:SharedKey)
RETURN k.id, k.name, collect(DISTINCT r0.name) AS roles, collect(DISTINCT r.name) AS via
```

Follow-up queries add what each key unlocks, the services that use it with tier and on-call, and
how many services depend on each of those. That decides the move order: lowest tier first.

Incident memory (`sre_agent/memory.py`) is a second, writable copy of the graph. Each finished
step becomes an edge to the incident:

```
(:Person)-[:COMPROMISED_IN]->(:SecurityIncident)
(:Credential)-[:REVOKED_IN]->(:SecurityIncident)
(:SharedKey)-[:EXPOSED_IN {version}]->(:SecurityIncident)
(:Person)-[:APPROVED]->(:SecurityIncident)
(:Service)-[:MOVED_IN {key, version}]->(:SecurityIncident)
(:SharedKey)-[:ROTATED_IN {from, to}]->(:SecurityIncident)
```

A pod has no disk that survives a kill, so the copy lives in `/dev/shm` and every edge is derived
from the key service's record. The new pod writes the same edges back when it starts (7 edges in
run 2, 9 in runs 3 and 5) and adds the rest as the run finishes (14). The report then runs this
over the map and the memory together:

```cypher
MATCH (p:Person {id: $pid})-[:HAS_ROLE]->(:Role)-[:INCLUDES*0..3]->(:Role)-[:CAN_READ]->(k:SharedKey)
WHERE NOT (k)-[:ROTATED_IN]->(:SecurityIncident {id: $run})
RETURN DISTINCT k.name
```

After a finished run it returns nothing, and the report says "shared keys this person could read
that are not rotated yet: none".

## Where state lives

| State | Where | Survives a pod kill |
|---|---|---|
| Which steps are done, the timers, the approval wait | Diagrid workflow history | Yes |
| Key versions, who holds what, request log, audit trail | The simulated key service, one document in Diagrid's key-value store | Yes |
| Who can reach what | `data/orbital.rl`, read-only, shipped in the image | Yes |
| What was done in the incident, as graph edges | A writable copy of the graph in pod memory (`/dev/shm`) | Yes, by rebuild. The new pod writes the same edges back from the key service's record when it starts, and a test checks it |
| Chat tasks | Nasiko's state store | Yes |
| Earlier turns of a chat | Memory | No |
