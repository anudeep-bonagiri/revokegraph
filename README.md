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

## Durable mode in 3 commands

Requires **Node ≥ 22.13** and the [Diagrid CLI](https://docs.diagrid.io/catalyst/references/cli-reference/intro).

```bash
npm install && cp .env.example .env        # then put your OPENAI_API_KEY in .env
npm run durable:setup                      # one-time: diagrid login + project + agent registration
npm run durable:ask                        # one durable agent turn on Diagrid Catalyst
```

`durable:ask` runs `diagrid dev run -f dev-catalyst.yaml`, which starts a Dapr sidecar connected to your Catalyst project and then runs the agent as a **Dapr Workflow**. Every LLM call and tool call is a checkpoint; open **Agents → graph-sre-agent** in the Catalyst dashboard to watch them.

- **Ask something else:** set `PROMPT="..."` in `.env` (or in your shell) before `npm run durable:ask`.
- **Durable A2A server** on :8000 (for Nasiko or any A2A client): `npm run durable:serve`.
- **No Diagrid account?** `npm run ask` runs the same agent without durability.

> ⚠️ Don't run `RUNNER=durable npm run ask` directly. Durable mode needs the sidecar that only `diagrid dev run` starts. Without it, the app stops with a message telling you which command to run.

## Quick start without durability (2 minutes)

```bash
npm install && cp .env.example .env        # add OPENAI_API_KEY (or see "Models" below)
npm run tools:demo                         # every graph tool, no LLM or key needed
npm run ask -- "Who is on call for the team that owns checkout-api?"
```

`.env` is loaded automatically by every script. Real environment variables take precedence over it.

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
| `MODEL=openai/gpt-5-mini` (default, with `REASONING_EFFORT=low`) | Any [Mastra model-router](https://mastra.ai/models) id, e.g. `anthropic/claude-sonnet-4-5` with `ANTHROPIC_API_KEY`. |

### L3: Durable execution (Diagrid Catalyst + Dapr)

Set `RUNNER=durable` and the same agent runs as a **Dapr Workflow** via [`@diagrid/agent-mastra`](https://github.com/diagridio/catalyst-quickstarts/tree/main/agents/mastra). Every LLM call and every tool call becomes a checkpointed activity. Kill the process mid-investigation and it resumes from the last completed step. It doesn't re-run the turn or re-pay for tokens.

```bash
npm run durable:setup    # one-time: diagrid login, project create, agent create (safe to re-run; PROJECT=name to change it)
npm run durable:ask      # = diagrid dev run -f dev-catalyst.yaml --approve       one durable turn (src/cli.ts)
npm run durable:serve    # = diagrid dev run -f dev-catalyst-a2a.yaml --approve   A2A server, each task a durable workflow
```

Watch runs in the Catalyst dashboard under **Agents → graph-sre-agent**. To see durability, `Ctrl+C` mid-turn and restart: Dapr redelivers the interrupted workflow and it finishes from its last checkpoint, which you can see in the dashboard. The starter does **not** yet reattach the original caller, because `invoke()` doesn't pin a workflow id, so a resent question starts a new run. Wiring that up (pin `workflowId`, then `schedule` + `waitFor`) is a good riff. Diagrid's [crash-recovery demo](https://github.com/diagridio/catalyst-quickstarts/tree/main/agents/mastra) (`crash_test.ts`) shows the pattern.

### L4: Deploy and govern (Nasiko)

`src/a2a/server.ts` exposes the agent over **A2A**: the agent card is at `/.well-known/agent-card.json` and JSON-RPC is at `/`. It accepts both v0.3 (`message/send`, `message/stream`) and v1.0 (`SendMessage`, `SendStreamingMessage`). `AgentCard.json` + `Dockerfile` are all [Nasiko](https://github.com/Nasiko-Labs/nasiko) needs.

```bash
# 1. Install the CLI and sign in (the published CLI targets hosted Nasiko by default)
curl -fsSL https://registry.nasiko.com/r/nasiko/install | bash
nasiko auth login            # browser/device-code sign-in. When it asks which coding agents
                             # should report sessions, press Enter with nothing selected to skip.

# 2. Try it locally first (the CLI talks to any A2A agent)
npm run serve
nasiko chat http://localhost:8000 "If redis-sessions goes down, what breaks?"

# 3. Give your Nasiko account a model. Deployed agents call LLMs through Nasiko's router,
#    which uses the key configured here, not your local .env. Without one, the free tier's
#    small daily allowance of platform model calls runs out fast (a single multi-step
#    question can use ~5-10 calls).
set -a; source .env; set +a     # so $OPENAI_API_KEY below isn't empty
nasiko llm-config create --name my-openai --provider openai --model gpt-5-mini \
  --api-key-secret OPENAI_API_KEY --secret-value "$OPENAI_API_KEY" \
  --embedding-provider openai --embedding-model text-embedding-3-small \
  --embedding-secret-name OPENAI_API_KEY --embedding-model-override
  # The embedding flags matter only if the graph was built with EMBEDDER=openai. Use the
  # same embedding model as the graph (text-embedding-3-small).
nasiko llm-config attach graph-sre-agent my-openai   # after the first deploy; or: nasiko llm-config set-default my-openai
nasiko llm-config get graph-sre-agent                # must say "source: attached" (or default), not "none"

# 4. Deploy
nasiko validate
nasiko deploy . --dry-run    # see what it will do
nasiko deploy . -y           # builds linux/amd64, pushes, registers; -y takes the next version
nasiko stop graph-sre-agent && nasiko start graph-sre-agent
                             # after a REdeploy: stop + start leaves only the newest version
                             # running (see "Debugging a deploy"). After a first deploy, just start.
nasiko deployments list      # real container state
nasiko chat --agent graph-sre-agent --new "Who should I page about stuck orders?"
```

Self-hosting instead? `git clone https://github.com/Nasiko-Labs/nasiko && docker compose up -d`, then `nasiko connect http://localhost:8080` before step 4.

**Debugging a deploy.** What we ran into getting this agent onto hosted Nasiko:

| Symptom | Cause / fix |
| --- | --- |
| `nasiko ps` says `running`, but chat returns 503 `agent workload is not running` | `nasiko ps` lags. `nasiko deployments list` shows the real state (`crashed`, `CrashLoopBackOff`) |
| Agent shows `Stopped` after a deploy | Start it: `nasiko start graph-sre-agent` (a chat doesn't wake it) |
| Old behaviour (or old errors) after a redeploy | Earlier deployments can keep running alongside the new one, and requests are spread across them. `nasiko stop` + `nasiko start` leaves only the current one (check with `nasiko deployments get graph-sre-agent`) |
| Crash loop with `GLIBC_2.39 not found` | Base image too old for Relate's x86 library. Keep `node:22-trixie-slim` |
| Crash loop with `mkdir '/tmp/tsx-…'` | Nasiko runs the container as another user (65534) on a read-only filesystem, and `tsx` needs a writable cache. The image compiles to `dist/server.mjs` and runs plain `node` |
| Every graph tool returns `internal error` | The graph file isn't readable by that user. The Dockerfile `chmod -R a+rX /app`s, and the agent logs `[graph] OK …` or `[graph] FAILED …` at boot |
| Old warnings look current in `nasiko logs` / the console | Nasiko stamps raw container output with the time it was *fetched*, and lists newest first. Trust the agent's own `[2026-…Z]` prefix on each line; every search also logs `[searchKnowledge] mode=vector+fulltext` or `mode=fulltext only` |
| `agent finished with status …`, or an empty answer | Check `nasiko logs`: each turn logs `[turn] step N: <tools>` and `[turn] finish=…` |
| `Today's free model calls are used up` | Step 3. Creating a config isn't enough: **attach** it (`nasiko llm-config attach graph-sre-agent my-openai`) or `set-default` it. `nasiko llm-config get graph-sre-agent` should say `source: attached` |
| The agent page says "No config … platform key" | Same as above: the config exists but isn't attached |
| `[searchKnowledge] vector search unavailable … 429` in the logs | Query embeddings aren't on your key. Embeddings resolve separately from chat: (1) the config's embedding model *if* `embedding_model_override` is set, (2) **the model named in the request, on the platform key**, (3) the config's embedding model, (4) the org default. Our agent names `text-embedding-3-small`, so it lands on (2), the platform key, unless the config has an embedding model **and** the override. Fix: `nasiko llm-config update my-openai --embedding-provider openai --embedding-model text-embedding-3-small --embedding-secret-name OPENAI_API_KEY --embedding-model-override --yes`. Until then, search falls back to full-text automatically. (Or build the graph with `EMBEDDER=hash`: no API call at all) |
| The model uses all its steps without answering | It gets one final call with tools disabled, which answers from what it found (`[turn] step budget … used up` in the logs). Raise `MAX_ITERATIONS` if that happens often |
| `AgentCard.json` changed after a deploy | `nasiko deploy -y` writes the new version back into it (and re-sorts the keys). Commit the version bump, or reset the formatting and keep only the new `version` |
| A chat keeps an earlier wrong answer in its history | `nasiko chat` continues the last conversation by default. Pass `--new` |

If `nasiko logs` is empty because the process dies before printing anything, reproduce Nasiko's conditions locally with the image `nasiko deploy` built:

```bash
docker run --rm --platform linux/amd64 --read-only --user 65534 -e OPENAI_API_KEY=dummy graph-sre-agent:<version>
```

#### What shows up in the Nasiko console

Deploy in **direct mode** (the image default, `RUNNER=direct`) and the console fills itself. Your agent pushes nothing; Nasiko records the calls it routes:

| In the console | Where it comes from |
| --- | --- |
| The agent, its status and logs (`nasiko ps`, `nasiko logs graph-sre-agent -f`) | The deployment; anything the agent prints |
| Chats and requests | Every A2A call goes through Nasiko's proxy |
| Tokens and cost per agent, user and session | Nasiko points the agent at its LLM router (`OPENAI_BASE_URL`, and a token as `OPENAI_API_KEY`); `src/model.ts` picks that up |
| Traces (`nasiko observe`) | OpenTelemetry spans to the collector Nasiko injects (`OTEL_*`) |

**The one requirement: forward `traceparent`.** Nasiko identifies the user and session from the W3C `traceparent` header on each A2A request, and its LLM router **rejects calls without it (403)**. The `Dockerfile` handles this with OpenTelemetry auto-instrumentation (`NODE_OPTIONS=--require @opentelemetry/auto-instrumentations-node/register`). It reads `traceparent` on the incoming request, adds it to every outgoing `fetch` (the LLM calls), and exports spans. Keep that line if you change the Dockerfile, and keep LLM calls on `fetch`-based clients.

To try the same setup outside Docker:

```bash
NODE_OPTIONS="--require @opentelemetry/auto-instrumentations-node/register" \
OTEL_NODE_ENABLED_INSTRUMENTATIONS=http,undici OTEL_TRACES_EXPORTER=console \
node --import tsx src/a2a/server.ts
```

Send a request with a `traceparent` header. The printed spans for the incoming request and the LLM calls share its trace id.

Nasiko's orchestrator can also route questions to your agent among others. Build a second agent, deploy both, and let Nasiko pick.

> **Durable mode on Nasiko isn't supported yet.** Model calls in durable mode run inside Dapr workflow activities, which don't carry the request's trace context, so Nasiko's router would reject them (403). They would also need Catalyst connection secrets. Use direct mode on Nasiko and durable mode with `diagrid dev run`. Carrying `traceparent` into the workflow (e.g. passing it in the workflow input and setting it as a header on the model) is a good stretch goal.
>
> The same rule applies if you add tools through Nasiko's MCP gateway: `tools/call` also needs the forwarded `traceparent`.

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
  durable-setup.sh        one-time Diagrid Catalyst setup (npm run durable:setup)
  build-graph.ts          JSON + markdown → .rl (chunking, entity linking, embeddings, indexes)
  query.ts                read-only Cypher from the terminal
  tools-demo.ts           call every tool without an LLM
  bench.ts                npm run bench: time + grade answers per model
  bench-nasiko.ts         npm run bench:nasiko: same, against the deployed agent
  bench-questions.ts      the questions and the facts each answer must contain
src/
  env.ts                  loads .env (imported first by every entry point)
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
- **Benchmark before and after.** `npm run bench` (local) and `npm run bench:nasiko` (your deployed agent) ask five standard questions, check each answer for the facts it must contain, and print time, steps, tokens and a score. Add your own questions in `scripts/bench-questions.ts`. See [Speed vs. answer quality](#speed-vs-answer-quality).
- **Add a tool.** Copy `exploreNeighborhood`, change the Cypher, then add it to `graphTools`. Keep outputs small: they go into the context window and, in durable mode, into a workflow checkpoint.

See **[IDEAS.md](IDEAS.md)** for hack prompts.

## Speed vs. answer quality

An agent turn is a chain of model calls: search, explore, look up on-call, answer. **Latency ≈ number of steps × time per step.** Reasoning effort mostly sets the time per step, and your tools mostly set the number of steps and how often the model gets it right.

**Measured** with `npm run bench`, the same five questions, one run each, so expect some variation:

| Model | Median | Slowest | Facts found | Perfect answers | Reasoning tokens / question |
| --- | --- | --- | --- | --- | --- |
| `gpt-5-mini`, default effort (medium) | 17.5 s | 47.8 s | 92% | 4/5 | ~700 |
| `gpt-5-mini@low` (**the default here**) | 12.1 s | 18.5 s | 89% | 3/5 | ~200 |
| `gpt-4.1-mini` (no reasoning) | 4.2 s | 6.4 s | 85% | 3/5 | 0 |

On hosted Nasiko (`npm run bench:nasiko`, `gpt-5-mini` at low effort through Nasiko's router), the median went from about **37 s to 13.5 s**, scoring 4/5 perfect, after switching from default to low effort. Nasiko adds about 1–2 s per question.

What we learned:

- **Reasoning effort is the biggest latency knob.** At its default effort, `gpt-5-mini` spends 12–19 s per step reasoning, and over 4–6 steps that's most of a minute. `low` is roughly 3× faster with nearly the same quality on these questions. `REASONING_EFFORT` sets it (`minimal|low|medium|high|none`), and `npm run bench -- openai/gpt-5-mini@medium` compares.
- **Non-reasoning models are fast but literal.** `gpt-4.1-mini` answers in about 5 s, but it takes tool results at face value: one empty result and it gives up ("no on-call person listed"). With our first tools it scored **49%**.
- **Smart, graph-powered tools beat more reasoning.** Moving the thinking into the graph raised `gpt-4.1-mini` from **49% to 85%** without making anything slower:
  - **Accept names as well as ids** (`resolveRef` in `src/tools/graph-tools.ts`). Models pass `"checkout-api"` where you expected `"svc-checkout"`. Resolve both, and return suggestions instead of an empty result.
  - **Answer the whole question in one traversal.** `whoIsOnCall(["INC-104"])` expands an incident to every service it touched, then to the owning teams and their on-call. Without it, the model had to chain 3–4 calls and often dropped a team.
  - **Prefer a dedicated tool over `runCypher`.** Writing correct Cypher is where weaker models fail most. Give them a named tool for each question shape that comes up often. A strong model can write the query once (see the technique under [Known limitations](#known-limitations)), and the cheap model just calls it.
  - **Never return nothing.** A failed embedding falls back to full-text search (`mode=fulltext only`), and a turn that runs out of steps gets one final tool-free call to answer from what it found.
- **Choosing a setup:** for live demos and chat UIs, use a fast model with strong tools (`gpt-4.1-mini`). For best answers at reasonable speed, use `gpt-5-mini@low` (the default). Default reasoning effort rarely paid off here. Re-run the bench when you change tools, instructions or the graph.

## 🎓 A Teachable Moment & Known limitations

- **Blast radius misses indirect dependents.** Ask "If redis-sessions goes down, what breaks?" and both `gpt-5-mini@low` and `gpt-4.1-mini` usually list only the services that depend on it **directly** (auth-svc, promo-engine). They miss storefront-web and checkout-api, which depend on it **through** those. The correct answer needs a variable-length traversal (`<-[:DEPENDS_ON*1..3]-`), and at low effort the model doesn't write that Cypher itself. This is a perfect candidate for a **dedicated tool**: try building `blastRadius` with your coding agent, then check it with `npm run bench` (the `blast` question). A working version is on the [`blast-tool`](../../tree/blast-tool) branch (it takes `gpt-5-mini@low` to 5/5).

  **Technique: let a strong model write the query once, then let a cheap model use it.** For a common or high-value question, temporarily switch to a smarter model with more reasoning (`MODEL=openai/gpt-5 REASONING_EFFORT=high`, or just ask your coding agent) and have it write and test a really good Cypher query against the graph (`npm run graph:query -- "…"`). Wrap that query in a tool with a clear description, then switch back to the fast, cheap model. It no longer has to work out the traversal; it only has to pick the tool. Run `npm run bench` before and after to see the gain.
- **Conversation history is in memory** (per A2A `contextId`, text only), so a restart forgets it.
- **One request per process at a time against the graph.** Relate's connection is synchronous, which is fine for a demo agent; use a pool or `queryAsync` for heavier traffic.

## Gotchas

- **One writer, many readers.** The agent opens the `.rl` read-only, so any number of agents and processes can share it. `graph:build` deletes and rewrites the file, so stop running agents first.
- **The `relate` CLI** may be older than the npm engine (1.5). Run `relate upgrade` if it complains about the file. `npm run graph:query` always works.
- **Durable mode needs `diagrid dev run`** (use `npm run durable:ask` / `durable:serve`). Started any other way, it checks for the Dapr sidecar first and stops with instructions if there isn't one.
- **Nasiko runs containers as an arbitrary user on a read-only filesystem.** Don't write to disk at runtime, keep files world-readable, and test with `docker run --read-only --user 65534`.
- **Nasiko builds `linux/amd64`, even on an Apple-silicon Mac.** Test that build with `docker build --platform linux/amd64 .`, not a plain `docker build` (ARM). Relate's x86 native library needs **glibc 2.39+**, so the image uses `node:22-trixie-slim` (Debian 13). `node:22-slim` (Debian 12, glibc 2.36) builds fine but crash-loops on start with `GLIBC_2.39 not found`. Alpine (musl) isn't supported at all.
- **Nasiko needs `traceparent` on LLM calls.** Keep the OpenTelemetry lines in the `Dockerfile`, or every LLM call from the deployed agent is rejected with 403 (see "What shows up in the Nasiko console").
- **On Nasiko, your `OPENAI_API_KEY` isn't used.** Nasiko replaces `OPENAI_BASE_URL` with its LLM router and `OPENAI_API_KEY` with a short-lived agent token. The router picks the real key from the config attached to the agent (`nasiko llm-config`), and falls back to a small free platform allowance if none is attached. That's how it attributes tokens and cost.
- **Your `.env` doesn't ship.** `.dockerignore` excludes it, so keys never end up in the image. On Nasiko, LLM keys come from `nasiko llm-config` and per-agent secrets from `nasiko secrets set`.
- **Licenses.** Relate, `@mastra/core`, Nasiko, Dapr and the A2A SDK are Apache-2.0. `@diagrid/agent-mastra` and `@diagrid/agent-core` are **BUSL-1.1**; check their terms if your hack outlives the weekend.
