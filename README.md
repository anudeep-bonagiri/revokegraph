# RevokeGraph

**A breach-response agent that finishes a credential rotation with every write applied once,
however many times the agent is killed in the middle.**

Demo video (5 minutes, narrated): https://revokegraph.vercel.app/demo.mp4
Status board (replays a real recorded run): https://revokegraph.vercel.app

Built at Durable Agents Hack Day (HackerSquad, San Francisco, December 11 2026) with Diagrid
Catalyst, CrewAI, Relate by Neo4j and Nasiko.

## The problem

For the security engineer on call: when someone is phished, every shared key they could read has
to be replaced in every service that holds it, in the right order. That is the part that does not
get done. GitGuardian retested the leaked secrets it had confirmed valid in 2022 and found more
than 64% still valid in January 2026
([State of Secrets Sprawl 2026](https://blog.gitguardian.com/the-state-of-secrets-sprawl-2026/)).
IBM's 2024 Cost of a Data Breach Report found stolen or compromised credentials were the most
common way in, at 16% of breaches, and those breaches took the longest to identify and contain,
nearly 10 months. The average breach in that report cost $4.88 million
([IBM, July 2024](https://newsroom.ibm.com/2024-07-30-ibm-report-escalating-data-breach-disruption-pushes-costs-to-new-highs)).

For the one phished engineer in this demo that is 2 shared keys, 5 services and 20 writes that
have to happen in order. A rotation that dies halfway is worse than none, and the obvious ways to
recover make it worse (`uv run compare`, offline, two seconds):

| Responder | After the kill it | Result |
|---|---|---|
| Careless A | starts the rotation again from the top | Two live keys, one of them tracked by nobody |
| Careless B | is killed after the first move, assumes the rest are done, and forces the old key to retire | `checkout-api` and `payments-gateway` go down |
| RevokeGraph | sends the one interrupted step again, and the key service applies it once | One live key, every service moved, old key retired |

## Measured on the deployed agent

Seven interruptions, December 11 2026, Pacific time. Six hit the agent running on Nasiko. In the
seventh a laptop worker was killed and the Nasiko pod finished the run. Every run finished under
the same Diagrid workflow id it started with. In every one the key service recorded **0 writes
applied more than once**.

| # | Time | Interrupted | Worker gone for | What the record shows |
|---|---|---|---|---|
| 1 | 2:11 PM | right after the key service applied the third service move, before Diagrid recorded it | about 40 s | `push payments-gateway`: sent 2, applied 1. 22 requests, 20 applied, one 503 retried |
| 2 | 2:31 PM | right after the replacement key was created, before Diagrid recorded it | about 30 s | `mint stripe_prod`: sent 2, applied 1. No third key version exists |
| 3 | 2:37 PM | same point as run 1, with 8 s timers between moves | 39 s | `push payments-gateway`: sent 2, applied 1 |
| 4 | 2:47 PM | same point as run 1. This is the run in the video | 49 s | `push payments-gateway`: sent 2, applied 1 |
| 5 | 2:53 PM | same point, and Nasiko did not restart the pod | 9 min 19 s | resumed 17 s after a manual `nasiko restart`. Sent 2, applied 1 |
| 6 | 3:05 PM | pod restarted during the model's triage call, and again while waiting for approval | n/a | the 90 s timer fired and the default order was used. The approval wait survived the second restart and then took the decision |
| 7 | 4:21 PM | the rotation was running on a laptop worker, which was killed from outside with `kill -9` after the first service move | 72 s | the pod on Nasiko, a different machine, resumed at `verify notifications-svc`. Sent 2, applied 1. 22 requests, 20 applied |

Runs 1 to 5 used the crash switch, which ends the process with `os._exit(1)` right after the key
service answered. Run 6 was an outside `nasiko restart`. Run 7 was an outside `kill -9` at a moment
nobody chose: it landed after the key service applied a health check and before Diagrid recorded
it. That run was started and approved from a laptop with the model step switched off, and it was
finished by the pod on Nasiko under the same id, `sre-cli_a7b43f51-070ff8fe`.

Run 1's id, the same before and after the kill:
`sre-ses_3e68bf2094884484a292528dac83f7f8-te8c96eda62be4ab0ae41e4fb9856814fsfa8f9d110b7244c3f01-cea65266`.

After each restart the new pod logs the step it resumed at and rebuilds the incident's graph
edges from the key service's record:

```
RECOVERY: resuming incident=sre-ses_9476...-b021ae3b at step [mint key-stripe-prod]; it was started by a process that is gone
[graph] incident memory rebuilt from the key service's record: 7 edges
```

Offline, `uv run pytest -q tests/test_kill_everywhere.py` kills the run at each of its 20 write
steps, once before and once after the key service applied the step, plus two kills around the
503. 42 of 42 end correctly and nothing is applied twice. It drives the real workflow function
with a small stand-in for Diagrid's replay.

## For judges: where each question is answered

| Question | Where |
|---|---|
| Was it interrupted in the middle of a side effect, and did anything happen twice? | The table above, the video from 3:03 (the kill is at 3:20), [The recovery test](#the-recovery-test) |
| Who is it for and what does failure cost? | [The problem](#the-problem) |
| Does graph state persist across the interruption? | [The graph](#the-graph), and the graph section of the `status` report |
| Does it pause for a person and resume the same run? | Phase 2 in [One run](#one-run-start-to-finish), run 6 above |
| How do I run it and what are its limits? | [Run it](#run-it), [Where state lives](#where-state-lives), [Limits](#limits) |

## One run, start to finish

```mermaid
flowchart TD
    A[Alert names the phished person] --> B[Shut off every login and token that belongs to that person]
    B --> C[The model picks which shared key to replace first]
    C --> D[Wait for the manager to approve]
    D --> E{Any shared key left?}
    E -- yes --> F[Create one replacement key]
    F --> G[Move one service to the new key]
    G --> H[Check that service works on the new key]
    H --> I{More services use this key?}
    I -- yes --> G
    I -- no --> J[Retire the old key only if every service passed its check]
    J --> E
    E -- no --> M[Report read back from the key service]
    G -. the demo kills the agent here .-> K[Agent killed in the middle of a move]
    K --> L[New agent starts with the same run and the same id]
    L == picks up at the same step and it cannot happen twice ==> G

    style K fill:#fdd,stroke:#c00
    style L fill:#dfd,stroke:#080
```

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
write carries a request id that is the same on every attempt:

```
<workflow instance id>:<step>:<target>

sre-ses_...-cea65266:push:key-stripe-prod:svc-payments
```

The key service (`sre_agent/world.py`) keeps the first answer for each request id. A repeat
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
| after the write was applied, before Diagrid recorded it | runs the step again | same request id, answers from its record | runs 1 to 5 and 7, offline test, 20 kill points |
| and the next worker is on another machine | runs the step again there | same request id, answers from its record | run 7 |
| on the 503, or between the 503 and its retry | retries with backoff | applies it once | offline test, 2 kill points, and every run |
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

## The recovery test

On the deployed agent. All three need an open incident that is waiting for approval. Without the
secret `CRASH_DEMO=1` the two crash switches are ignored and the approval goes through as normal.

| How | What it interrupts |
|---|---|
| `approve #crash` | The process exits right after the key service applied the third service move, before Diagrid recorded it |
| `approve #crash-mint` | The process exits right after the replacement key was created, before Diagrid recorded it. This is the moment a careless restart creates a second key |
| `approve slow`, then kill or restart the pod from outside | Any step you like |

What to look for afterwards:

- `status` in the chat: "Applied more than once: 0" and one row with 2 sent, 1 applied, 1 answered from record.
- Nasiko logs: a line starting `RECOVERY: resuming incident=` naming the step it resumed at.
- Diagrid Console, Workflows: one `revokegraph.incident` run with the same id before and after, and one step that took much longer than the others.
- The graph section of `status`: the same edges after the restart as before it.

Offline, with no accounts:

```bash
uv run pytest -q tests/test_kill_everywhere.py     # 42 kill points, 0 applied twice
uv run compare                                     # the careless responders next to RevokeGraph
```

## Run it

You need [uv](https://docs.astral.sh/uv/). It installs Python 3.12 for you if you do not have it.

Offline, with no `.env` and no accounts:

```bash
uv sync
uv run pytest -q            # 76 tests, 44 of them kill the run at every step
uv run compare              # the careless responders next to RevokeGraph
```

The graph `data/orbital.rl` is already built. Run `uv run graph-build` only if you change
`data/seed` or `data/docs`. It rewrites the file.

The live agent needs the four `DAPR_*` values from a Diagrid agent identity in `.env` (see
`.env.example`), and a Nasiko account for the hosted version. Setup is the same as the
[starter](https://github.com/jpadams/durable-agents-starter-repo). To use the crash switches
locally, add `CRASH_DEMO=1` to `.env`.

```bash
uv run world reset          # put the simulated key service back to its starting state
uv run ask "alert: Bram Lindqvist was phished"
uv run ask "approve"        # or "approve #crash" with CRASH_DEMO=1, then:
uv run ask "status wait"
uv run world                # key versions, request log and audit trail
```

On Nasiko, upload the folder, add the `DAPR_*` secrets, then run `nasiko restart <agent id>`
(secrets only apply on restart, not on stop and start). In the chat: `reset`, the alert, `approve`
or `approve slow`, `status`. The agent still answers the starter's on-call questions too.

Status board: `node board/local.js .env`, then open http://127.0.0.1:8793. It reads the key
service every two seconds and draws the people, keys and services as a map: red is what the
stolen account can still use, black is on a replacement key.

## What is simulated

The identity and key service is simulated (`sre_agent/world.py`). No real identity provider, cloud
account or secret is touched. The health check is simulated too: it confirms the service holds the
new key and that the key is live. Orbital Pizza, its people and its services are fictional and come
from the starter. The approval is whoever types `approve` in the chat. Nothing checks that it is
the manager.

What is real: the Diagrid workflow with its retries, timers and approval wait, the key-value store
the key service writes to, the Relate graph and its queries, the CrewAI agent and its model call,
and the interruptions. The crash switch really ends the process and Nasiko really starts a new
pod.

## What was built today, and what came from the starter

From [jpadams/durable-agents-starter-repo](https://github.com/jpadams/durable-agents-starter-repo):
the A2A server, the CrewAI agent wiring, the Diagrid runner with crash recovery for model calls,
the Orbital Pizza graph and the on-call tools. `BUILD_NOTES.md` is the starter author's log.

Built during the event:

- `sre_agent/revoke.py`: the incident workflow, its steps, the approval gate and the chat commands
- `sre_agent/world.py`: the simulated key service with its request log and audit trail
- `sre_agent/access.py` and the `exposure_map` tool: the permission queries
- `sre_agent/memory.py`: the incident's edges in the graph
- `sre_agent/compare.py`: the careless responders
- roles, credentials, shared keys and data assets in `data/seed/entities.json` and `build_graph.py`
- `board/`: the status board (one page and a small local server that reads the key service)
- `tests/test_revokegraph.py` and `tests/test_kill_everywhere.py`
- a fix to the starter's `graph-build`, which appended to the old graph file when run twice

## Limits

- One incident at a time, and one person per incident. There is one agent in this system. The
  parent is a workflow, not a second agent.
- The graph memory is a view of the key service's record. If the two ever disagree, the key
  service is right.
- If the pod is killed while the agent is still doing triage, that model call waits for the next
  message in the same chat. After 90 seconds the workflow stops waiting for it and uses the
  graph's default order. A kill after approval needs nothing.
- Send `reset` before a new alert. A second alert without it starts from the last run's key
  state, and the graph section of the report can then say "not rotated yet: none" before the new
  run has rotated anything.
- Do not send `reset` while a rotation is running. A write that is already in flight can land on
  the fresh state.
- The report's headline says the shared keys were rotated whenever the run ends. If a health check
  failed, the old key is left in place and the check lines show it, but the headline does not
  change.
- After five kills in about 45 minutes Nasiko stopped restarting the pod. `nasiko restart <agent id>`
  brought it back and the run resumed: it had waited 9 minutes with no worker and then finished in
  17 seconds under the same id.
- Diagrid's free plan allows 50 workflows. Each incident uses two.
