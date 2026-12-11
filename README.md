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

For the one phished engineer in this demo that is 2 shared keys, 5 services and 20 writes that
have to happen in order. One wrong retry leaves a stolen Stripe key live, or takes checkout and
payments down.

A kill during one rotation, handled three ways (`uv run compare`, offline, takes two seconds):

| Responder | After the kill it | Result |
|---|---|---|
| Careless A | starts the rotation again from the top | Two live keys, one of them tracked by nobody |
| Careless B | is killed after the first move, assumes the rest are done, and forces the old key to retire | `checkout-api` and `payments-gateway` go down |
| RevokeGraph | sends the one interrupted step again, and the key service applies it once | One live key, every service moved, old key retired |

Demo video (4 minutes, captions, no sound): https://revokegraph.vercel.app/demo.mp4

Status board: `node board/local.js .env`, then open http://127.0.0.1:8793. It reads the key
service every two seconds and draws the people, keys and services as a map: red is what the
stolen account can still use, black is on a replacement key. A public copy that replays a
recorded run is at https://revokegraph.vercel.app.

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

**Measured on the deployed agent, December 11 2026, 2:11 PM Pacific.** `approve #crash` made the
pod exit right after the key service applied the third service move. A new pod was up 40 seconds
later and the run finished with no one typing. The run sent 22 requests to the key service. 20 were
applied. One got a 503 and was retried. One was sent again after the restart and was answered from
the record. Nothing was applied twice. The run id was the same before and after the kill:
`sre-ses_3e68bf2094884484a292528dac83f7f8-te8c96eda62be4ab0ae41e4fb9856814fsfa8f9d110b7244c3f01-cea65266`.
A second run at 2:31 PM killed the pod right after the replacement key was created. No second key
was made, and the new pod rebuilt the incident's 7 graph edges from the key service's record when
it started.

## The recovery test

Three ways to interrupt it. All need an open incident that is waiting for approval. Without the
secret `CRASH_DEMO=1` the two crash switches are ignored and the approval goes through as normal.

| How | What it interrupts |
|---|---|
| `approve #crash` (with the secret `CRASH_DEMO=1`) | The process exits right after the key service applied the third service move, before Diagrid recorded it |
| `approve #crash-mint` (same secret) | The process exits right after the replacement key was created, before Diagrid recorded it. This is the moment a careless restart creates a second key |
| `approve slow`, then Nasiko's pod killer | Any step you like |

What to look for afterwards:

- `status` in the chat: "Applied more than once: 0" and one row with 2 sent, 1 applied, 1 answered from record.
- Nasiko logs: a line starting `RECOVERY: resuming incident=` naming the step it resumed at.
- Diagrid Console, Monitor, Workflows: one `revokegraph.incident` run with the same id before and after, and one step that took much longer than the others.
- The graph: the report's graph section lists the same edges after the restart as before it.

Offline, `uv run pytest -q tests/test_kill_everywhere.py` kills the run at each of its 20 write
steps, once before and once after the key service applied the step, plus two kills around the
503. 42 of 42 end correctly and nothing is applied twice. It drives the real workflow function
with a small stand-in for Diagrid's replay.

Killing the pod while the incident waits for approval is also safe. The wait is part of the
workflow, so the new pod comes back still waiting.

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

## How the four tools are used

| Tool | What it does here |
|---|---|
| **Relate** | Holds the permission graph next to the starter's service graph. One pattern finds every shared key a person could read and every service that uses it: `(:Person)-[:HAS_ROLE]->(:Role)-[:INCLUDES*0..3]->(:Role)-[:CAN_READ]->(:SharedKey)<-[:USES_KEY]-(:Service)`. Follow-up queries add the owner and on-call for each service. Each finished step is also written as an edge to a `:SecurityIncident` node (`REVOKED_IN`, `EXPOSED_IN`, `APPROVED`, `MOVED_IN`, `ROTATED_IN`), so a graph query over the map and the memory answers "what can this person still reach". See `sre_agent/access.py` and `sre_agent/memory.py`. |
| **CrewAI** | One agent with one judgment: given the exposure map, which key to rotate first and why. It only advises on the order. It cannot revoke or rotate anything, and if it does not answer in 90 seconds the workflow carries on with the graph's default order. |
| **Diagrid** | The incident is one workflow (`revokegraph.incident`) with the agent's triage as a child workflow. Every write to the key service is an activity with a retry policy, the approval is a durable wait, and the simulated key service keeps its state in Diagrid's key-value store. |
| **Nasiko** | Hosts the agent, routes the model call, shows the trace and cost, and is where the pod gets killed. The report comes back through the same chat. |

The model call sits before the risky steps on purpose. After approval nothing needs a model, so a
killed run finishes by itself.

## Why a step cannot happen twice

Diagrid runs a step again when the process died before its result was recorded. That is the
dangerous window: the outside world has changed and the workflow does not know it yet. So every
write carries a request id that is the same on every attempt:
`<workflow instance id>:<step>:<target>`. The key service applies each request id once. A repeat
changes nothing and gets the first answer back. The key service also refuses to retire a shared
key that a service still holds.

## Where state lives

| State | Where | Survives a pod kill |
|---|---|---|
| Which steps are done, the approval wait | Diagrid workflow history | Yes |
| Key versions, who holds what, request log, audit trail | The simulated key service, stored in Diagrid's key-value store | Yes |
| Who can reach what | `data/orbital.rl`, read-only, shipped in the image | Yes |
| What was done in the incident, as graph edges | A writable copy of the graph in pod memory (`/dev/shm`) | Yes, by rebuild. The new pod writes the same edges back from the key service's record when it starts, and a test checks it |
| Chat tasks | Nasiko's state store | Yes |
| Earlier turns of a chat | Memory | No |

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

## What is simulated

The identity and key service is simulated (`sre_agent/world.py`). No real identity provider, cloud
account or secret is touched. The health check is simulated too: it confirms the service holds the
new key and that the key is live. Orbital Pizza, its people and its services are fictional and come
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
- `board/`: the status board (one page and a small local server that reads the key service)
- roles, credentials, shared keys and data assets in `data/seed/entities.json` and `build_graph.py`
- `tests/test_revokegraph.py` and `tests/test_kill_everywhere.py`
- a fix to the starter's `graph-build`, which appended to the old graph file when run twice

## Limits

- One incident at a time, and one person per incident.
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
