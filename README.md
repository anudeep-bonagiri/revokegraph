# RevokeGraph

For the security engineer on call: when someone is phished, every shared key they could read has
to be replaced in every service that holds it, in the right order. That is the part that does not
get done. GitGuardian retested the leaked secrets it had confirmed valid in 2022 and found more
than 64% still valid in January 2026
([State of Secrets Sprawl 2026](https://blog.gitguardian.com/the-state-of-secrets-sprawl-2026/)).

RevokeGraph does that part. It walks a permission graph to find every shared key the person could
reach, asks their manager to approve, and replaces each key one service at a time. It runs as one
durable workflow, so killing the agent in the middle cannot leave a second live key behind or
retire a key that a service still uses.

The same kill, handled three ways (`uv run compare`, offline, takes two seconds):

| Responder | After the kill it | Result |
|---|---|---|
| Careless A | starts the rotation again from the top | Two live keys, one of them tracked by nobody |
| Careless B | trusts its last note and retires the old key | `checkout-api` and `payments-gateway` go down |
| RevokeGraph | sends the one interrupted step again, and the key service applies it once | One live key, every service moved, old key retired |

Demo video: _link to be added_

Built at Durable Agents Hack Day (HackerSquad, San Francisco, December 11 2026) with CrewAI,
Relate by Neo4j, Diagrid and Nasiko.

## The demo

**1. What it does.** Send the agent an alert in the Nasiko chat:

```
alert: Bram Lindqvist was phished
```

It revokes Bram's own credentials straight away, with no approval and no model call. It then reads
the graph: Bram is in `crust-engineers`, which includes two secret-reader roles, which can read
`stripe_prod` and `orders_db_readonly`. Five services use those two keys. The CrewAI agent looks at
that map and decides which key to rotate first. The workflow then pauses for Bram's manager.

```
approve slow
```

For each key it creates one replacement, moves the services one at a time starting with the least
critical, health-checks each one, and retires the old key only when all of them pass. `slow` adds
eight seconds between moves so there is time to kill the pod.

**2. What goes wrong.** The pod is killed during the rotation. At that moment one replacement key
exists, some services hold it and some still hold the exposed one.

**3. What happens next.** Nasiko starts a new pod. Diagrid picks the same run up where it left off.
The interrupted step is sent again, the key service sees it has already applied it and answers
from its record, and the rotation carries on with no one typing anything. `status` shows the
report, read back from the key service and the graph, not from the agent's memory:

```
- ✅ Personal access revoked: 3 of 3
- ✅ stripe_prod: exactly one live key (v2)
- ✅ stripe_prod: 3 of 3 services moved and healthy
- ✅ stripe_prod: exposed key retired
...
| push | payments-gateway | 2 sent | 1 applied | 1 answered from record |
Applied more than once: 0. Re-sent after a restart and answered from the key service's record: 1.
```

## The recovery test

Three ways to interrupt it. All need an open incident that is waiting for approval.

| How | What it interrupts |
|---|---|
| `approve #crash` (with the secret `CRASH_DEMO=1`) | The process exits right after the key service applied the third service move, before Diagrid recorded it |
| `approve #crash-mint` | The process exits right after the replacement key was created, before Diagrid recorded it. This is the moment a careless restart creates a second key |
| `approve slow`, then Nasiko's pod killer | Any step you like |

What to look for afterwards:

- `status` in the chat: "Applied more than once: 0" and one row with 2 sent, 1 applied, 1 answered from record.
- Nasiko logs: a line starting `RECOVERY: resuming incident=` naming the step it resumed at.
- Diagrid Console, Monitor, Workflows: one `revokegraph.incident` run with the same id before and after, and one step that took much longer than the others.
- The graph: the report's graph section lists the same edges after the restart as before it.

Killing the pod while the incident waits for approval is also safe. The wait is part of the
workflow, so the new pod comes back still waiting.

## How the four tools are used

| Tool | What it does here |
|---|---|
| **Relate** | Holds the permission graph next to the starter's service graph. One traversal answers "what could this person reach": `(:Person)-[:HAS_ROLE]->(:Role)-[:INCLUDES*]->(:Role)-[:CAN_READ]->(:SharedKey)<-[:USES_KEY]-(:Service)`. Each finished step is also written as an edge to a `:SecurityIncident` node (`REVOKED_IN`, `EXPOSED_IN`, `APPROVED`, `MOVED_IN`, `ROTATED_IN`), so one query over the map and the memory answers "what can this person still reach". See `sre_agent/access.py` and `sre_agent/memory.py`. |
| **CrewAI** | One agent with one judgment: given the exposure map, which key to rotate first and why. It only advises on the order. It cannot revoke or rotate anything, and if it does not answer in 90 seconds the workflow carries on with the graph's default order. |
| **Diagrid** | The incident is one workflow (`revokegraph.incident`) with the agent's triage as a child workflow. Every write to the key service is an activity with a retry policy, the approval is a durable wait, and the simulated key service keeps its state in Diagrid's key-value store. |
| **Nasiko** | Hosts the agent, routes the model call, shows the trace and cost, and is where the pod gets killed. The report comes back through the same chat. |

The model call sits before the risky steps on purpose. After approval nothing needs a model, so a
killed run finishes by itself.

## Why a step cannot happen twice

Diagrid runs a step again when the process died before its result was recorded. That is the
dangerous window: the outside world has changed and the workflow does not know it yet. So every
write carries the same key on every attempt, `<workflow instance id>:<step>:<target>`. The key
service applies a key once and answers repeats from its record. It also refuses to retire a key
that a service still holds.

## Where state lives

| State | Where | Survives a pod kill |
|---|---|---|
| Which steps are done, the approval wait | Diagrid workflow history | Yes |
| Key versions, who holds what, request log, audit trail | The simulated key service, stored in Diagrid's key-value store | Yes |
| Who can reach what | `data/orbital.rl`, read-only, shipped in the image | Yes |
| What was done in the incident, as graph edges | A writable copy of the graph in `/dev/shm` | Rebuilt from the key service's record on every boot |
| Chat tasks | Nasiko's state store | Yes |
| Earlier turns of a chat | Memory | No |

## Run it

You need the four `DAPR_*` values from a Diagrid Catalyst agent identity in `.env` (see
`.env.example`), and a Nasiko account for the hosted version. Setup is the same as the
[starter](https://github.com/jpadams/durable-agents-starter-repo).

```bash
uv sync
uv run graph-build          # rebuild data/orbital.rl from data/seed and data/docs
uv run pytest -q            # 32 tests, offline
uv run compare              # the careless responders next to RevokeGraph, offline

uv run world reset          # put the simulated key service back to its starting state
uv run ask "alert: Bram Lindqvist was phished"
uv run ask "approve"        # or "approve #crash" with CRASH_DEMO=1, then:
uv run ask "status wait"
uv run world                # key versions, request log and audit trail
```

On Nasiko, upload the folder, add the `DAPR_*` secrets, then run `nasiko restart <agent id>`
(secrets only apply on restart, not on stop and start). In the chat: `reset`, the alert, `approve`
or `approve slow`, `status`. The agent still answers the starter's on-call questions too.

## What is simulated

The identity and key service is simulated (`sre_agent/world.py`). No real identity provider, cloud
account or secret is touched. Orbital Pizza, its people and its services are fictional and come
from the starter. The approval is whoever types `approve` in the chat; nothing checks that it is
the manager.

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
- `tests/test_revokegraph.py`
- a fix to the starter's `graph-build`, which appended to the old graph file when run twice

## Limits

- One incident at a time, and one person per incident.
- The graph memory is a view of the key service's record. If the two ever disagree, the key
  service is right.
- If the pod is killed while the agent is still doing triage, that model call waits for the next
  message in the same chat. After 90 seconds the workflow stops waiting for it and uses the
  graph's default order. A kill after approval needs nothing.
- Diagrid's free plan allows 50 workflows. Each incident uses two.
