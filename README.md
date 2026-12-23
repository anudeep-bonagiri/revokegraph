# RevokeGraph

When someone gets phished, RevokeGraph changes the locks. It finds every shared production key that
person could read, replaces each one in every service that uses it, and finishes the job even if the
agent is killed halfway.

[![tests](https://github.com/anudeep-bonagiri/revokegraph/actions/workflows/tests.yml/badge.svg)](https://github.com/anudeep-bonagiri/revokegraph/actions/workflows/tests.yml)

**[Live demo](https://revokegraph.vercel.app)** | **[5 minute video](https://revokegraph.vercel.app/demo.mp4)** | **[How it works](docs/how-it-works.md)** | 2nd place, Durable Agents Hack Day (San Francisco, December 2026)

[![Replay of a recorded run: five apps are exposed through two shared keys, the agent is crashed partway through, a new one takes over, and every app ends up on a new key](docs/img/replay.gif)](https://revokegraph.vercel.app)

<sub>A real run of the deployed agent, played back faster than it happened. The company and its key service are simulated.</sub>

## The problem

Shutting off a phished employee's login takes seconds. The shared keys they could read are the hard
part: a payment key or a database password sits in several services at once, and each one has to move
to the new key before the old one can be switched off. GitGuardian retested the leaked secrets it had
confirmed valid in 2022, and
[more than 64% still worked in January 2026](https://blog.gitguardian.com/the-state-of-secrets-sprawl-2026/).

An agent can do that work, but agents crash. A rotation that dies halfway can be worse than none, and
the two obvious ways to recover both fail. `uv run compare` crashes a short
simulation of each partway through the same rotation:

| After the crash, the responder | Result |
|---|---|
| starts again from the top | Two live keys, and nobody is tracking one of them |
| assumes the moves had finished, and forces the old key off | Services still using it break: `checkout-api` and `payments-gateway` go down |
| **RevokeGraph:** sends the interrupted step again under the same idempotency key | One live key, every service moved, old key retired |

## The hard part

The dangerous moment is after a change has been made and before the agent has recorded it. The
outside world has moved on, and the workflow doesn't know.

```mermaid
%%{init: {"sequence": {"mirrorActors": false}}}%%
sequenceDiagram
    participant A as Agent (first process)
    participant D as Diagrid workflow
    participant K as Key service
    participant B as Agent (new process)
    D->>A: run step "move payments-gateway"
    A->>K: move payments-gateway, key = {run}:push:{key}:{service}
    K-->>A: applied
    Note over A: killed before it can report back
    D->>B: no result recorded, run the step again
    B->>K: same move, same key
    K-->>B: already applied, here is the first answer
    B->>D: step done
    Note over D,K: sent twice, applied once
```

Two pieces make this safe:

1. **The whole incident is one durable workflow.** Diagrid (built on Dapr) keeps the step history
   outside the process, so a new process continues the same run under the same id.
2. **Every write carries an idempotency key made from the run and the step**, never from the attempt.
   The key service keeps the first answer for each one, so a repeat changes nothing.

## Measured on the deployed agent

We interrupted seven runs on December 11 2026. Six were on the deployed agent, and the seventh began on
a laptop worker and was finished by the deployed one. Every run finished under the
workflow id it started with, and the key service recorded **0 writes applied more than once**.

| Interrupted | Times | What happened |
|---|---|---|
| Right after a service moved, before that was recorded | 4 | The move was sent twice and applied once. In one of these the platform did not bring the agent back, so the run waited 9 minutes until we restarted it, then finished |
| Right after the replacement key was created, before that was recorded | 1 | No second replacement key was created |
| Restarted during the model's reasoning, and again while waiting for approval | 1 | A 90 second timer moved on without the model. The approval wait survived the restart |
| `kill -9` from outside, at a moment nobody chose | 1 | A worker on a different machine finished the run |

[Every run, with times and ids](docs/interruptions.md). Offline, the test suite also kills the run
before and after each of its 20 writes, and once between a simulated 503 and its retry: 41 kill points,
all ending in the correct state.

## How it works

1. **Contain.** Shut off the person's own logins, then query the permission graph for every shared key
   they could read. No model, no approval.
2. **Triage.** The model reads that map and suggests which key to replace first.
3. **Approve.** The run waits for a person. The wait survives a restart too.
4. **Rotate.** For each key: create one replacement, move and check its services one at a time, then
   retire the old key.

The choices behind that:

- **The model only gives advice, and only before the risky part.** It picks which key to rotate first.
  It cannot revoke or rotate anything, and nothing after the approval needs it, so once a new
  process starts, a crashed run finishes without anyone typing anything.
- **Access is a graph question.** Bram has no direct grant on either key. He reaches both through a
  role that includes another role, which one Cypher pattern finds:
  `(:Person)-[:HAS_ROLE]->()-[:INCLUDES*0..3]->()-[:CAN_READ]->(:SharedKey)`.
- **The old key goes last.** The least critical service moves first. If any service fails its check, the rest stay
  on the key that works and the old key is not retired.
- **The report comes from the key service's own log**, not from what the agent says it did.

| Built with | For |
|---|---|
| [Diagrid Catalyst](https://www.diagrid.io) (Dapr Workflow) | The durable run, retries, timers, the approval wait, and storage outside the process |
| Relate by Neo4j | The permission graph: 118 nodes, 362 relationships |
| [CrewAI](https://www.crewai.com) | The agent that suggests the order |
| Nasiko | Hosting, and the pod we kept killing |

More in [docs/how-it-works.md](docs/how-it-works.md): the workflow code, the idempotency protocol, the
graph queries, and where each piece of state lives.

## Try it

No accounts or API keys needed, only [uv](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/anudeep-bonagiri/revokegraph.git
cd revokegraph
uv sync
uv run compare       # the three recoveries above, side by side
uv run pytest -q     # 89 tests, including the 41 kill points
```

To run the live agent on Diagrid and Nasiko, see [docs/running-it-live.md](docs/running-it-live.md).

## Where to look in the code

| File | What it is |
|---|---|
| [`sre_agent/revoke.py`](sre_agent/revoke.py) | The incident workflow. Start with `incident_workflow` |
| [`sre_agent/world.py`](sre_agent/world.py) | The simulated key service. `act` is where a repeat becomes a no-op |
| [`sre_agent/access.py`](sre_agent/access.py) | The graph queries that find what a person could reach |
| [`sre_agent/memory.py`](sre_agent/memory.py) | The incident as graph edges, rebuilt from the record after a restart |
| [`sre_agent/compare.py`](sre_agent/compare.py) | The two careless responders |
| [`tests/test_kill_everywhere.py`](tests/test_kill_everywhere.py) | A small stand-in for the workflow runtime that kills the run at every step |
| [`tests/test_store_and_failed_runs.py`](tests/test_store_and_failed_runs.py) | What happens when the store or a health check fails |
| [`board/`](board) | The website and the [engineering view](https://revokegraph.vercel.app/board.html) |

The files above, the access data in the graph and `tests/test_revokegraph.py` are ours. The agent
server, the CrewAI and Diagrid wiring and the fictional company come from Jeremy Adams's
[event starter](https://github.com/jpadams/durable-agents-starter-repo), with small edits to connect the
incident. [See everything we changed](https://github.com/anudeep-bonagiri/revokegraph/compare/929f572...main).

## Limits

- **The identity and key service is simulated.** No real identity provider, cloud account or secret is
  touched. The workflow, the storage, the graph, the model call and the crashes are real.
- **It relies on the key service honoring idempotency keys.** Some real ones do (AWS Secrets Manager takes a
  `ClientRequestToken`). One that doesn't would need a lookup before each write.
- **Approval is whoever types `approve` in the chat.** A real version has to check who that is.
- **A rotation that fails for good needs a person.** The old key stays in place, the report says what is
  unfinished, and a new incident is refused until someone sorts it out.
- **One incident at a time**, for one person.

## Team

[Anudeep Bonagiri](https://github.com/anudeep-bonagiri), Sailaxman Koppula,
[Shrithik Senthilkumar](https://github.com/shrithik2007) and [Steven Ortega](https://github.com/Jynx-hub).
