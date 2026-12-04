# 🍕 Graph Agent Hackathon Starter

**Mastra agents** reasoning over a **Relate** knowledge graph (GraphRAG, from a single read-only `.rl` file), made crash-proof with **Diagrid Catalyst / Dapr durable workflows**, and deployed + governed as an A2A agent on **Nasiko**.

Everything works out of the box on a fictional company, **Orbital Pizza**: 15 microservices, 5 teams, 10 engineers, 8 incidents, 6 runbooks, and the postmortems that tie them together. Ask the agent things like:

> *"Orders are stuck in 'preparing' again. What happened last time, which runbooks apply, and who's on call for the teams involved?"*
>
> *"If redis-sessions goes down, what breaks, and has that happened before?"*
>
> *"Which team causes the most incidents, and what do their postmortems have in common?"*

The interesting answers need **both** the text (postmortems mention *why*) and the graph (ownership, dependencies and on-call are never fully written down). That's what GraphRAG means here.

```mermaid
flowchart LR
    user([You / other agents]) -- A2A --> nasiko[Nasiko<br/>gateway · routing · LLM router · observability]
    nasiko -- A2A JSON-RPC --> a2a[src/a2a/server.ts]
    a2a --> runtime{RUNNER}
    runtime -- direct --> agent[Mastra Agent<br/>src/agent.ts]
    runtime -- durable --> dapr[Diagrid Catalyst<br/>Dapr Workflow] --> agent
    agent -- tools --> tools[GraphRAG tools<br/>src/tools/graph-tools.ts]
    tools -- read-only Cypher --> rl[(data/orbital.rl<br/>Relate graph)]
```

---

## Quick start (5 minutes)

Requires **Node ≥ 22.13**.

```bash
npm install
npm run tools:demo                       # L1: every graph tool, no LLM or key needed
export OPENAI_API_KEY=sk-...             # or see "Models" below
npm run ask -- "Who is on call for the team that owns checkout-api?"
```

## Levels: add one technology at a time

Each level works on its own. Stop wherever your hack needs you to.

### L0: The graph (Relate)

`data/orbital.rl` is a complete Relate database in **one file**, built from `data/seed/entities.json` and the markdown in `data/docs/`. The agent opens it **read-only**.

```bash
npm run graph:query                                     # default query: incidents → root cause → team
npm run graph:query -- "MATCH (s:Service {name:'checkout-api'})-[:DEPENDS_ON*1..3]->(d) RETURN DISTINCT d.name"
npm run graph:build                                     # rebuild after editing seed/docs
```

Prefer a REPL? Install the Relate CLI (`curl -sSfL https://relatedb.ai/install.sh | bash`) and run `relate query -d data/orbital.rl --read-only`. To get a Neo4j Browser on it, run `relate serve --database data/orbital.rl --read-only --bolt 7687 --http 7474`.

**Graph model:**

```
Domain graph   (:Person)-[:MEMBER_OF | ON_CALL_FOR]->(:Team)<-[:OWNED_BY]-(:Service)-[:DEPENDS_ON {mode}]->(:Service)
               (:Incident {severity, date})-[:ROOT_CAUSE | IMPACTED]->(:Service)
               (:Person)-[:RESPONDED_TO {role}]->(:Incident)-[:USED_RUNBOOK]->(:Runbook)-[:APPLIES_TO]->(:Service)

Lexical graph  (:Document {kind})-[:HAS_CHUNK]->(:Chunk {heading, text, embedding})-[:MENTIONS]->(:Entity)
               (:Document)-[:ABOUT]->(:Incident | :Runbook)
```

Every domain node also has the `:Entity` label plus `id` and `name`. Indexes: full-text `chunk_text` and `entity_text`, and vector `chunk_embedding`.

### L1: GraphRAG tools (no LLM)

`src/tools/graph-tools.ts` has seven Mastra tools. Each one is a parameterised Cypher query plus a zod schema:

| Tool | What it does |
| --- | --- |
| `searchKnowledge` | Hybrid **full-text + vector** search over chunks (reciprocal-rank fusion). Each hit lists the entities it mentions, which is your way into the graph. |
| `exploreNeighborhood` | Everything one hop from an entity: owners, deps, dependents, incidents, responders, runbooks, on-call. |
| `whoIsOnCall` | Current on-call (`ON_CALL_FOR`) for the teams owning given services, or every service an incident touched. Past responders are a different thing, and the model needed a tool to keep them apart. |
| `findConnection` | Shortest path between two entities through the domain graph. |
| `findEntities` | Fuzzy name → id lookup. |
| `describeGraph` | Labels, relationship patterns and property keys, so the LLM can write Cypher. |
| `runCypher` | Escape hatch for LLM-written Cypher. It's **guarded**: `EXPLAIN` must classify it as a read, the handle is read-only anyway, and there's a statement timeout and a row cap. |

`npm run tools:demo` calls each tool directly. Use it while you build new tools.

### L2: The agent (Mastra)

`src/agent.ts` defines the agent **once**: instructions, model and tools. `npm run ask -- "..."` runs one turn.

**Models** (`src/model.ts`, first match wins):

| Set | Uses |
| --- | --- |
| `OLLAMA_ENDPOINT=http://localhost:11434/v1` (+ `OLLAMA_MODEL`) | Local model, no key. Use one that's good at tool calls, e.g. `qwen3:8b`. |
| `OPENAI_BASE_URL` (+ `OPENAI_API_KEY`) | Any OpenAI-compatible endpoint. **Nasiko sets this for deployed agents.** |
| `MODEL=openai/gpt-5-mini` (default) | Any [Mastra model-router](https://mastra.ai/models) id, e.g. `anthropic/claude-sonnet-4-5` with `ANTHROPIC_API_KEY`. |

### L3: Durable execution (Diagrid Catalyst + Dapr)

Set `RUNNER=durable` and the same agent runs as a **Dapr Workflow** via [`@diagrid/agent-mastra`](https://github.com/diagridio/catalyst-quickstarts/tree/main/agents/mastra). Every LLM call and every tool call becomes a checkpointed activity. Kill the process mid-investigation and it resumes from the last completed step. It doesn't re-run the turn or re-pay for tokens.

```bash
# one-time setup
diagrid login
diagrid project create graph-hack --deploy-managed-kv --wait --use
diagrid agent create graph-sre-agent --wait

diagrid dev run -f dev-catalyst.yaml --approve       # one durable turn (src/cli.ts)
diagrid dev run -f dev-catalyst-a2a.yaml --approve   # the A2A server, each task a durable workflow
```

Watch runs in the Catalyst dashboard under **Agents → graph-sre-agent**. To see durability, `Ctrl+C` mid-turn and restart: Dapr redelivers the interrupted workflow and it finishes from its last checkpoint, which you can see in the dashboard. The starter does **not** yet reattach the original caller, because `invoke()` doesn't pin a workflow id, so a resent question starts a new run. Wiring that up (pin `workflowId`, then `schedule` + `waitFor`) is a good riff. Diagrid's [crash-recovery demo](https://github.com/diagridio/catalyst-quickstarts/tree/main/agents/mastra) (`crash_test.ts`) shows the pattern.

### L4: Deploy and govern (Nasiko)

`src/a2a/server.ts` exposes the agent over **A2A**: the agent card is at `/.well-known/agent-card.json` and JSON-RPC is at `/`. It accepts both v0.3 (`message/send`, `message/stream`) and v1.0 (`SendMessage`, `SendStreamingMessage`). `AgentCard.json` + `Dockerfile` are all [Nasiko](https://github.com/Nasiko-Labs/nasiko) needs.

```bash
npm run serve                                    # A2A server on :8000

# Nasiko CLI (talks to any A2A agent, server optional)
curl -fsSL https://registry.nasiko.com/r/nasiko/install | bash
nasiko chat http://localhost:8000 "If redis-sessions goes down, what breaks?"

# Deploy to a Nasiko server (git clone nasiko && docker compose up -d → http://localhost:8080)
nasiko connect http://localhost:8080
nasiko validate
nasiko deploy .
nasiko chat --agent graph-sre-agent "Who should I page about stuck orders?"
```

Deployed agents send LLM calls through Nasiko's router (`OPENAI_BASE_URL`, short-lived token). Cost shows up per agent, and `nasiko observe` gives traces. Its orchestrator can route questions to your agent among others. So build a second agent, deploy both, and let Nasiko pick.

> Inside a Nasiko container the default is `RUNNER=direct`. Durable mode needs the container to reach a Catalyst project: set the Dapr/Catalyst connection variables from your Diagrid project as `nasiko secrets`. It's a stretch goal, not a requirement.

---

## Project layout

```
AgentCard.json            A2A identity + skills (Nasiko reads it; the server serves it)
Dockerfile                node:22-slim (Relate needs glibc, so no Alpine)
docker-compose.yml        `docker compose up` = the A2A server on :8000
dev-catalyst*.yaml        `diagrid dev run` configs (CLI turn / A2A server)
data/
  orbital.rl              ← the graph (committed; rebuild with npm run graph:build)
  seed/entities.json      teams, people, services, deps, incidents, runbooks
  docs/**.md              postmortems, runbooks, architecture (frontmatter: id, title, kind, about)
scripts/
  build-graph.ts          JSON + markdown → .rl (chunking, entity linking, embeddings, indexes)
  query.ts                read-only Cypher from the terminal
  tools-demo.ts           call every tool without an LLM
src/
  graph/db.ts             read-only Relate connection, sanitize(), write guard
  graph/embed.ts          embedders: `hash` (offline toy) | `openai`
  tools/graph-tools.ts    the GraphRAG tools ← start riffing here
  agent.ts                the Mastra agent (instructions + tools + model)
  model.ts                model selection
  runtime/index.ts        RUNNER=direct | durable
  a2a/server.ts           A2A server for Nasiko
  cli.ts                  one-shot question
```

## Make it yours

- **Swap the domain.** Replace `data/seed/entities.json` and `data/docs/`, adjust the labels in `build-graph.ts`, run `npm run graph:build`, and update `INSTRUCTIONS` in `src/agent.ts` and `AgentCard.json`.
- **Real embeddings.** `EMBEDDER=openai npm run graph:build`. The embedder is recorded in the graph, and the search tool uses the same one at query time. The default `hash` embedder is a deterministic bag-of-words toy so everything runs offline. Beat it.
- **Add a tool.** Copy `exploreNeighborhood`, change the Cypher, then add it to `graphTools`. Keep outputs small: they go into the context window and, in durable mode, into a workflow checkpoint.

See **[IDEAS.md](IDEAS.md)** for hack prompts.

## Gotchas

- **One writer, many readers.** The agent opens the `.rl` read-only, so any number of agents and processes can share it. `graph:build` deletes and rewrites the file, so stop running agents first.
- **The `relate` CLI** may be older than the npm engine (1.5). Run `relate upgrade` if it complains about the file. `npm run graph:query` always works.
- **Durable mode needs `diagrid dev run`** (or Catalyst connection env vars). Without it, `RUNNER=durable` can't reach a workflow engine. Use `RUNNER=direct`.
- **History** is kept per thread (A2A `contextId`) in memory, as user and assistant text only. Persisting it is a good riff.
- **Licenses.** Relate, `@mastra/core`, Nasiko, Dapr and the A2A SDK are Apache-2.0. `@diagrid/agent-mastra` and `@diagrid/agent-core` are **BUSL-1.1**; check their terms if your hack outlives the weekend.
