# 🍕 Graph Agent Hackathon Starter

A **[CrewAI](https://crewai.com)** agent that answers on-call questions from a **[Neo4j Relate](https://relatedb.ai)**
knowledge graph (GraphRAG over one read-only `.rl` file). It runs as a crash-proof durable workflow on
**[Diagrid](https://www.diagrid.io)** and is deployed and governed on **[Nasiko](https://www.nasiko.com)**. You drive it
from the Nasiko and Diagrid web consoles.

It works out of the box on a fictional company, **Orbital Pizza**: 15 microservices, 5 teams,
10 engineers, 8 incidents, 6 runbooks, and the postmortems that tie them together. Ask it:

> *"Orders are stuck in 'preparing' again. What happened last time, which runbooks apply, and who's on call?"*
>
> *"If redis-sessions goes down, what breaks, and has that happened before?"*

Good answers need **both** the text (postmortems say *why*) and the graph (ownership, dependencies
and on-call are never fully written down). That's GraphRAG.

```mermaid
%%{init: {"flowchart": {"diagramPadding": 160, "wrappingWidth": 280}}}%%
flowchart LR
    you([You in the Nasiko console<br/>or another agent]) -- A2A --> nasiko[Nasiko<br/>gateway · LLM router · cost · logs]
    diagrid[Diagrid<br/>durable workflows · crash recovery<br/>agent identity · workflow history]
    subgraph proc [agent process]
        agent[CrewAI agent<br/>instructions + 8 graph tools<br/>search · blast radius · on-call · Cypher]
        engine[Neo4j Relate engine<br/>Python SDK · graph in memory]
    end
    nasiko --> agent
    proc <-- runs the agent loop<br/>checkpoints every step --> diagrid
    agent --> engine
    engine -- loads read-only --> rl[(data/orbital.rl<br/>graph file on disk)]
```

---

## What you need

- A **Diagrid Cloud** account (the free plan is fine)
- A **Nasiko** account (the free plan is fine): <https://free.app.nasiko.com>
- An **OpenAI API key** (or another provider, see [Models](#models))
- This repo, cloned or forked

## 1. Diagrid Console: create the agent's identity

1. Sign in to the Diagrid Console. A project called **`default`** is ready, with the state, pub/sub
   and agent-registry components already set up. Pick it in the project dropdown at the top.
2. Create an agent named **`graph-sre-agent`** (or any name: it becomes your `DAPR_APP_ID`).
   In the console it's under **Manage → Agents** *(the create button's location is unconfirmed; if
   you can't find it, use the [Diagrid CLI](#diagrid-cli))*:
   ```bash
   diagrid login
   diagrid agent create graph-sre-agent --project default --wait
   ```
   Until something connects, it shows **"Waiting to register"**. That's expected.
   Each agent name is its own identity with its own workflows. Use a separate one (e.g.
   `graph-sre-agent-dev`) for local runs, so they don't pick up your deployed agent's work.
3. Open the agent and find **Authentication details**. Keep this page open. You'll copy four values
   into Nasiko:

   | The Diagrid Console shows | Environment variable |
   | --- | --- |
   | the agent's name | `DAPR_APP_ID` (= `graph-sre-agent`) |
   | HTTP URL | `DAPR_HTTP_ENDPOINT` |
   | GRPC URL | `DAPR_GRPC_ENDPOINT` |
   | API token (copy button) | `DAPR_API_TOKEN` (secret: don't paste it anywhere else) |

## 2. Nasiko console: deploy the agent

1. **Make a zip of the repo** with `git archive`, so your `.env`, virtualenv and `.git` stay out of it:
   ```bash
   git archive --format=zip -o graph-sre-agent.zip HEAD
   ```
2. **Upload it.** In the Nasiko console choose **Deploy** and upload the zip *(menu names
   unconfirmed on hosted Nasiko)*. Leave **Advanced → Persistent storage** **off**. The free plan refuses it, and the agent doesn't
   need it. The first build takes several minutes, because CrewAI's dependencies are large.
3. **Add the Diagrid values.** Open the agent (**Fleet → Agents → graph-sre-agent**) and scroll to
   **Secrets**. Add the four `DAPR_*` values from step 1 (Name / Value → **Add or replace**). The agent
   reads secrets as environment variables **when it starts**, so restart it after adding them
   (step 5). Secrets you keep in your own **Settings → Secrets** apply to every agent you own. That's
   where `OPENAI_API_KEY` shows up as *Inherited*.
4. **Give it a model.** Your OpenAI key goes in an **LLM config attached to the agent**. Deployed
   agents call models through Nasiko's router, which uses that config, not your `.env`. Without one,
   the agent falls back to a small free platform allowance that a few questions use up. Keep the
   config's model in step with the agent's (`gpt-6.1-terra` by default). *(Where to attach it in the
   web UI is unconfirmed. The CLI way is at the bottom: `nasiko llm-config attach`.)*
5. **Restart it.** After adding the secrets, click **Stop** and then **Start** at the top of the agent
   page (a new deploy can also show *Stopped*). If it was already running, it doesn't have the
   secrets yet. It may show *Pending* for a minute or two while the image downloads. Then click
   **Try it** and ask:
   *"If redis-sessions goes down, what breaks, and has that happened before?"*

## 3. Watch it in the consoles

**Diagrid Console**
- **Manage → Agents → graph-sre-agent**: the agent is now registered. It shows the role, goal,
  system instructions, **Available tools** (`blast_radius`, `who_is_on_call`, …), the model
  (gpt-6.1-terra, max iterations 12), and **Agent workflows**: one run per question, *RUNNING* or
  *COMPLETED*, with its duration.
- **Monitor → Workflows**: click a `dapr.crewai.GraphSreAgent.workflow` run to see its input (your
  question and its history) and output (the answer). The **Graph** tab shows each step:
  `call_llm_activity` → `execute_tool_activity` → `call_llm_activity` … → end, with the time each
  one took. **History** and **Relationships** have the details.
- **Monitor → Topology**: the agent and the components it uses.

**Nasiko console**
- **Chat**: every conversation with the agent, with the answer time and **View trace** /
  **View session**.
- The agent's page: activity, logs, versions and builds, tokens and cost.

**Why "durable" matters:** every LLM call and tool call is a checkpoint in Diagrid. If the agent
crashes mid-question, the workflow picks up from the last finished step. It doesn't start over or pay
for those tokens again.

**See it happen.** Add the agent secret `CRASH_DEMO=1` and restart the agent. Then ask a question
containing `#crash`, e.g. *"#crash Who is on call for the team that owns checkout-api?"*. The agent
kills itself during its first tool call, like an out-of-memory crash. Nasiko restarts the container,
the workflow carries on from its checkpoint (watch it in the Diagrid Console), and the answer shows up
in the same chat turn: no need to ask again. This needs a Nasiko release with durable-agent stream
recovery. The agent keeps its A2A tasks in Nasiko's state store and declares the
`urn:nasiko:a2a:resumable-tasks:v1` extension in its card, so when the reply stream is cut, Nasiko
keeps the turn open and asks the restarted agent for the task (A2A `GetTask`) until the workflow has
finished (`sre_agent/get_task.py`).
If you closed the chat before it finished, send **"continue"** in the same conversation: the resumed
question waits for a new message there and returns its answer (`sre_agent/recovery.py`).
(Stop and Restart in the console don't show this: they let the question in progress finish first.)

**Spotting a recovery.** The chat looks normal, just slower. Look for `RECOVERY:` in the agent's logs
(`nasiko logs <agent-id> -n 1000 | grep RECOVERY`, or the agent's Logs tab):
`RECOVERY: resuming workflow=… at execute_tool_activity` when the restarted container picks the
question up, then `RECOVERY: turn collected …` when Nasiko fetches the answer. In the Diagrid Console the
run stays green; the interrupted step just takes much longer than usual (it includes the restart).

## 4. See the graph

There's no database server. The agent runs the Neo4j Relate engine **inside its own process**
through the `relate-db` Python package, and the engine opens `data/orbital.rl` **read-only** and
holds the graph in memory (`sre_agent/db.py`). The whole graph is that one file: you copy, commit
and ship it with the code.

To look at it yourself, serve the same file read-only over Bolt with the
[Relate CLI](https://relatedb.ai) (`curl -sSfL https://relatedb.ai/install.sh | bash`):

```bash
relate serve --database data/orbital.rl --read-only --bolt 7687 --http 7474 --auth neo4j:hackathon
```

Open the [Neo4j Browser](https://browser.neo4j.io), connect to `neo4j://localhost:7687` as
`neo4j` / `hackathon`, and try:

```cypher
CALL db.schema.visualization()
```

```cypher
MATCH p = (:Incident {id:'INC-104'})-[*1..2]-() RETURN p
```

Always pass `--auth`. Without it, Relate generates a token and saves it as a file next to the
database.

**Graph model**

```
Domain graph   (:Person)-[:MEMBER_OF | ON_CALL_FOR]->(:Team)<-[:OWNED_BY]-(:Service)-[:DEPENDS_ON {mode}]->(:Service)
               (:Incident {severity, date})-[:ROOT_CAUSE | IMPACTED]->(:Service)
               (:Person)-[:RESPONDED_TO {role}]->(:Incident)-[:USED_RUNBOOK]->(:Runbook)-[:APPLIES_TO]->(:Service)

Lexical graph  (:Document {kind})-[:HAS_CHUNK]->(:Chunk {heading, text})-[:MENTIONS]->(:Entity)
               (:Document)-[:ABOUT]->(:Incident | :Runbook)
```

Every domain node also has the `:Entity` label plus `id` and `name`. The full-text indexes are
`chunk_text` and `entity_text`.

## 5. Make it yours

To change the agent you'll want it running locally. You need **Python 3.12** and
[uv](https://docs.astral.sh/uv/):

```bash
uv sync                      # install
cp .env.example .env         # add OPENAI_API_KEY and the four DAPR_* values from step 1
uv run ask "Who is on call for the team that owns checkout-api?"    # one durable question
```

> **One agent identity, one running copy.** A local run and the deployed agent with the same
> `DAPR_APP_ID` share the same Diagrid workflows, and either one may pick up the other's work.
> Stop the deployed agent while you test locally, or create a second Diagrid agent (e.g.
> `graph-sre-agent-dev`) for local runs.

**Where things live**

| File | What it is |
| --- | --- |
| `sre_agent/agent.py` | The agent: role, goal and instructions (CrewAI's `backstory`) |
| `sre_agent/tools.py` | The 8 graph tools. Each one is a Cypher query in a `@tool` function. **Start riffing here.** |
| `sre_agent/durable.py` | Runs each question as a Diagrid workflow (Diagrid's `DaprWorkflowAgentRunner`) |
| `sre_agent/server.py` | The A2A server Nasiko talks to |
| `sre_agent/get_task.py` | A2A `GetTask` that finishes a task cut by a restart, from its workflow |
| `sre_agent/nasiko_state.py` | Nasiko's durable A2A task store (vendored; in memory when `NASIKO_STATE_URL` is unset) |
| `data/seed/entities.json`, `data/docs/**.md` | The source data. Rebuild the graph with `uv run graph-build` |
| `AgentCard.json` | The agent's name, description, skills and **version** (bump it for each deploy) |

**Ideas**
- **Add a tool.** Copy a tool in `sre_agent/tools.py`, change the Cypher, and add it to `GRAPH_TOOLS`.
  Give every optional argument a default, return a JSON string, and keep the output small: it goes
  into the model's context and into a workflow checkpoint.
- **Let a strong model write the query once.** For a common question, have a smart model (or your
  coding agent) write and test a really good Cypher query, then wrap it in a tool. The cheap, fast
  model only has to pick the tool. `blast_radius` was built this way: without it, the agent missed
  indirect dependents.
- **Swap the domain.** Replace the seed data and docs, `uv run graph-build`, then update the
  instructions in `agent.py` and `AgentCard.json`.
- **Check you didn't make it worse.** `uv run bench` asks five standard questions and checks each
  answer for the facts it must contain.

More in **[IDEAS.md](IDEAS.md)**.

## Models

`MODEL` is a [LiteLLM](https://docs.litellm.ai/docs/providers) model string, default
`openai/gpt-6.1-terra` with `REASONING_EFFORT=low` (OpenAI shut down `gpt-5-mini` on 2026-12-11; this is its
listed replacement). Other options: `anthropic/claude-sonnet-4-5` (with
`ANTHROPIC_API_KEY`), or a local Ollama model (`OLLAMA_ENDPOINT`, `OLLAMA_MODEL`). On Nasiko, the
model comes from the attached LLM config.

**Speed vs. quality.** A question is a chain of model calls, so **latency ≈ steps × time per step**.
Reasoning effort sets the time per step, and good tools cut the number of steps. With
`gpt-5-mini@low` this agent scored **5/5** on `uv run bench` in about 65 s for all five questions
(roughly 8–18 s each). `gpt-6.1-terra@low` hasn't been benchmarked yet: run `uv run bench` and compare. In earlier measurements (the TypeScript version), default (medium) effort
was about 3× slower without better answers on these questions. Non-reasoning models are faster but take tool results literally, which is why the
tools resolve names as well as ids and never come back empty.

## Known limitations

- **Conversation history is in memory** (per A2A conversation, text only), so a restart forgets it.
  Storing it in Diagrid state is a good riff.
- **Same-turn crash recovery needs a recent Nasiko** (one with durable-agent stream recovery) and a
  crash that the restarted agent finishes within Nasiko's recovery window (a few minutes). On an older
  Nasiko, or if the chat was closed, the resumed question waits (up to 15 minutes,
  `RECOVERY_WAIT_SECONDS`) for your next message in the same chat ("continue"), because Nasiko's router
  only serves LLM calls for a flow that's still open. Locally (no router) it finishes on its own. That
  fallback's state is in memory, which is fine for one replica.
- **CrewAI runs as one agent here, not a Crew.** Diagrid's durable runner wraps a single `Agent`.
  Multi-agent ideas work best as several durable agents talking over A2A, with Nasiko routing between
  them.
- **Licenses.** Relate, CrewAI, Nasiko, Dapr and the A2A SDK are open source. Diagrid's `diagrid`
  package is **BUSL-1.1**; check its terms if your hack outlives the weekend.

---

## Optional: command-line equivalents

Everything above works from the consoles. These do the same from a terminal, plus a few things the
consoles don't.

### Local

```bash
uv run serve              # the A2A server on :8000 (what Nasiko runs)
uv run ask "..."          # one question from the terminal
uv run tools-demo         # call every graph tool directly: no LLM, no key, no Diagrid
uv run graph-query "MATCH (s:Service)-[:OWNED_BY]->(t:Team) RETURN t.name, collect(s.name)"
uv run graph-build        # rebuild data/orbital.rl from data/seed + data/docs
uv run bench              # five questions, graded; MODEL=... / REASONING_EFFORT=... to compare
uv run pytest -q          # unit tests: no Diagrid, no model, no network
docker compose up         # the image on :8000, with .env
```

### Nasiko CLI

```bash
curl -fsSL https://registry.nasiko.com/r/nasiko/install | bash
nasiko auth login

git archive --format=zip -o graph-sre-agent.zip HEAD
nasiko upload graph-sre-agent.zip                      # version comes from AgentCard.json
nasiko secrets set --agent graph-sre-agent DAPR_API_TOKEN '<token>'   # and the other three DAPR_*
nasiko llm-config create --name my-openai --provider openai --model gpt-6.1-terra \
  --api-key-secret OPENAI_API_KEY --secret-value "$OPENAI_API_KEY"
nasiko llm-config attach graph-sre-agent my-openai     # creating isn't enough: attach it
nasiko start graph-sre-agent
nasiko chat --agent graph-sre-agent --new "Who should I page about stuck orders?"
nasiko chat http://localhost:8000 "..."                # also talks to a local `uv run serve`
nasiko deployments ls                                  # the real container state (`nasiko ps` lags)
nasiko logs graph-sre-agent
```

Don't pass `--writable` on the free plan. Nasiko refuses it, and the agent stays marked writable for
later uploads too (turn **Persistent storage** off in the console to reset it). After a **re**deploy,
run `nasiko stop` and then `nasiko start`, so older versions don't keep running and compete for the
same Diagrid workflows.

### Diagrid CLI

```bash
# install: see https://docs.diagrid.io/catalyst/references/cli-reference/intro
diagrid login
diagrid agent create graph-sre-agent --project default --wait # create the agent identity
diagrid project list                                    # HTTP and GRPC URLs for each project
diagrid agent get graph-sre-agent --project default -o json   # token: .status.appIds[0].status.apiToken (secret!)
```

### Troubleshooting

| Symptom | Fix |
| --- | --- |
| Chat says *Durable mode needs your Diagrid connection…* | A `DAPR_*` secret is missing, or was added after the agent started. Add all four, then **Stop + Start** the agent |
| Chat error *The model `gpt-5-mini` has been deprecated* | OpenAI shut it down on 2026-12-11. Point your LLM config at `gpt-6.1-terra` (`nasiko llm-config update <config> --model gpt-6.1-terra`) and set `MODEL` to match |
| Chat returns 503 *agent workload is not running* | **Start** the agent, or wait out *Pending*. `nasiko deployments ls` shows the real state |
| Upload refused: *Writable agents are not on Free* | Turn **Persistent storage** off in the console (the CLI can't), then upload again |
| *Today's free model calls are used up* | Attach an LLM config to the agent (step 2.4) |
| A question hangs, or runs in the wrong place | Another process with the same `DAPR_APP_ID` (an old deploy, a local run) took the workflow. Stop it |
| Every graph tool returns *internal error* | The graph file isn't readable. The Dockerfile runs `chmod -R a+rX /app`; keep it |
| Crash loop with empty logs | Usually something writing to disk at startup. Nasiko containers have a read-only root and no `/tmp`; only `/dev/shm` (memory, lost on restart) is writable. See BUILD_NOTES item 8 |
| CLI `stop`/`start` says *you don't have permission* | The agent was deleted and recreated under the same name. Use its id from `nasiko agents ls` (`nasiko stop <id>`), or the console's buttons |
| A fix doesn't seem to take after a redeploy | The previous container may still be answering. Wait a minute and compare `Started server process` in the logs with your chat time |

[BUILD_NOTES.md](BUILD_NOTES.md) records everything we ran into while building this, and why the
code looks the way it does.
