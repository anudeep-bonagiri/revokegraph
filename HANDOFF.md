# HANDOFF — building the "simple" version

> **Naming (from the user, 2026-12-07):** "Diagrid Catalyst" is the OLD name. The durable execution
> platform is now **Diagrid**, its web UI is the **Diagrid Console**, and the hosted offering (and its
> free plan) is **Diagrid Cloud**. Use these names in docs and code.
>
> **2026-12-07 update: Mastra is out, CrewAI is in.** Branch **`crewai`** (off `simple`) ports the
> agent to **Python**: CrewAI + `diagrid[crewai]` + `relate-db` + `a2a-sdk`. The TypeScript code is
> gone from that branch. Read **`BUILD_NOTES.md`** first: everything we hit and fixed, plus a
> checklist of what's still unverified on Nasiko. Most of this file still applies (Diagrid, Nasiko,
> Relate facts). Read "Mastra"/"npm"/`src/*.ts` below as history. Key differences:
> - **Read-only filesystem:** CrewAI writes under HOME at import, and Nasiko Free has NO writable path
>   (`--writable` is refused: "not on Free"). The Dockerfile creates CrewAI's dirs at build time.
>   See BUILD_NOTES.md item 8. Don't tell participants to use `--writable`.
> - The traceparent fix is now `sre_agent/trace.py`: encoded in the workflow instance id, so it
>   doesn't depend on in-memory state and survives restarts.
> - The Python SDK **does** write the agent-registry record, so "Waiting to register" should be gone.
> - **Nasiko's chat client sends a v0.3 method name with a v1.0 body.** `NasikoCompat` in server.py fixes
>   it up (BUILD_NOTES item 13). Test the A2A path locally with `nasiko chat http://localhost:8000 "hi"`.
> - **Once an agent is marked writable, plain `nasiko upload` keeps that and Free refuses it.** Reset with the
>   UI's Persistent storage switch, or `POST /api/agents/upload` with `writable=false`.
> - Commands: `uv sync`, `uv run serve | ask | bench | tools-demo | graph-build | graph-query`.

Read this first if you're a new agent picking up this repo. It records the goal,
the decisions made, what has been **verified**, the live account state, and the
plan with acceptance checks. Delete this file in the final PR.

## Goal

A **fully simplified** hackathon starter that does one path well:
**Mastra agent → durable on Diagrid (Dapr Workflows) → deployed on Nasiko → GraphRAG over a read-only Relate `.rl` file**,
driven by participants from the **Nasiko and Diagrid web UIs** (minimal CLI).
Plus a section on viewing the `.rl` graph in a Neo4j Browser via `relate serve`.

The full CLI-driven version (direct + durable runners, bench, deploy troubleshooting,
llm-config walkthrough, etc.) is preserved on the **`classic`** branch.

## Decisions (made with the user)

1. **Retrieval = full-text search + graph traversal. No embeddings in the simple version.**
   - Answers were already correct with full-text only. Removes embedding API calls, embedding 429s,
     the Nasiko embedding override (`--embedding-model-override`), and trace-forwarding for tool calls.
   - Don't keep the `hash` embedder (it's just word overlap again).
   - OpenAI embeddings = optional exercise for later (show a paraphrase query full-text misses,
     e.g. "customers billed twice" vs "charged twice").
2. **Durable-only** on Nasiko (RUNNER=durable), connecting to Diagrid with 4 env vars (no `diagrid dev run`).
3. **Branch:** default plan = new branch `simple` → PR to `main` (user hasn't explicitly confirmed; ask if unsure).

## Verified facts (with evidence, 2026-12-04..07)

### Diagrid
- A container connects to Diagrid with exactly these env vars (what `diagrid dev run` injects):
  `DAPR_APP_ID=graph-sre-agent`, `DAPR_GRPC_ENDPOINT=https://grpc-prj14647515.cloud.r1.diagrid.io:443`,
  `DAPR_HTTP_ENDPOINT=https://http-prj14647515.cloud.r1.diagrid.io:443`, `DAPR_API_TOKEN=<secret>`.
  Verified: durable A2A server started locally WITHOUT dev run using only these → worker connected, workflow completed.
- Token (CLI): `diagrid agent get graph-sre-agent --project <p> -o json` → `.status.appIds[0].status.apiToken`. Never print it.
- **Two projects both have an agent `graph-sre-agent`** (confirmed 2026-12-07):
  - `default` (endpoints `prj14549830`): auto-created by Diagrid with components **kvstore, pubsub, agent-registry**
    ready. The user created the agent here via the UI (Dec 4). This is what the user's console shows.
    It has 1 completed workflow from an earlier run.
  - `graph-hack` (endpoints `prj14647515`): created by `npm run durable:setup` (classic). All my CLI/durable tests used this.
  - **Decision: the workshop uses the `default` project** (zero component setup). Switch tests to `default` endpoints:
    `https://grpc-prj14549830.cloud.r1.diagrid.io:443` / `https://http-prj14549830.cloud.r1.diagrid.io:443`.
- Diagrid web UI (screenshots from the user):
  - Project dropdown at top, e.g. `cobra-taun-we › default`.
  - Manage → **Agents** → agent shows "**Waiting to register**" until a workload connects under its identity. The UI suggests
    `diagrid dev run --project default --id graph-sre-agent -- <cmd>`; we use the 4 env vars instead. Registration should
    happen when our runner starts with that project's endpoints + token (unverified for `default`, verify).
  - **Agent page → "Authentication details" (confirmed by screenshot):** shows `HTTP URL (DAPR_HTTP_ENDPOINT)`,
    `GRPC URL (DAPR_GRPC_ENDPOINT)`, `API TOKEN (DAPR_API_TOKEN)` (hidden, with copy + rotate buttons) and
    `WORKLOAD IDENTITY` (spiffe://…/ns/prj-<id>/<agent>), each with a copy button. `DAPR_APP_ID` = the agent name.
    **Workshop flow: copy these 3 + the app id into Nasiko agent Settings → Secrets.**
  - **"Waiting to register" is an SDK gap, not our bug (investigated 2026-12-07):** the `graph-hack` agent ran many
    durable workflows (including via `diagrid dev run`) and still shows "Waiting to register". `@diagrid/agent-mastra`
    0.2.0 (latest on npm) and diagridio/typescript-ai main (Dec 3) only BUILD the registry record (`runner.getMetadata()`),
    and never write it. The .NET/Python SDKs write it to the project's `agent-registry` state component
    (`.WithCatalyst(new DiagridCatalystOptions{ Registry = new RegistryMetadata{ ResourceName = "agent-registry" }})`).
    Workflows still run and show under Monitor → Workflows; only the Agents page and topology details are affected.
    Don't guess the registry key format. **Ask Diagrid:** the key format, or whether TS registration is coming. Optional
    later: write `getMetadata()` to `agent-registry` ourselves once the format is known.
  - Monitor → **Workflows** lists `dapr.mastra.GraphSreAgent.workflow` executions, with Input (prompt, threadId), Output
    (answer text), and a Graph / History of each `diagrid.mastra.invoke…` activity. Great for showing durability in the workshop.
  - Monitor → **Topology** shows agent → agent-registry / kvstore / pubsub.

### The blocker to fix: trace header lost in durable mode
- Nasiko's LLM router **rejects (403)** any agent LLM call without the inbound A2A request's W3C `traceparent`
  (docs/AGENT_LIFECYCLE.md + TOKEN_ATTRIBUTION.md in Nasiko-Labs/nasiko).
- Direct mode works via OTel auto-instrumentation (Dockerfile `NODE_OPTIONS=--require @opentelemetry/auto-instrumentations-node/register`).
- **Durable mode: model calls run inside Dapr activities (triggered from the gRPC work stream) → `traceparent=MISSING`.**
  Verified locally with a mock LLM (see "Test harness").
- Fix design (no vendor patching):
  - `@diagrid/agent-mastra` `DaprWorkflowAgentRunner` exposes `modelInvoker` getter + `setModelInvoker(fn)` (callable before/after `start()`).
  - Model-activity input (`InvokeModelInput`) contains `threadId` (= our A2A `contextId`).
  - In `DurableRuntime.ask`: capture current traceparent (`propagation.inject(context.active(), carrier)` from `@opentelemetry/api`,
    pin to the version auto-instrumentations uses, ~1.9.x — Mastra requires api <1.10) → `Map<threadId, traceparent>`; delete in `finally`.
  - Wrap: `runner.setModelInvoker(input => context.with(propagation.extract(ROOT_CONTEXT, {traceparent}), () => base(input)))`.
    The undici instrumentation then injects the header on the fetch.
  - With no embeddings, tools make no outbound calls, so tool activities need nothing.
    (If embeddings come back: tools only get `{toolCallId}` from the bridge — map toolCallId→traceparent from the model
    output's `toolCalls`, and wrap each tool's `execute` BEFORE `runner.start()`; the bridge builds invokers from `agent.listTools()` at start.)
- **Open risk — crash recovery on Nasiko:** the map is in memory, so activities resumed after a container restart have no
  traceparent, and Nasiko's router also needs the flow to still be live. Test: long question → `nasiko restart` mid-turn →
  watch resumed activities. Option if needed: encode traceparent into the `threadId`. **Don't claim crash recovery on Nasiko
  in the README until tested.**

### Nasiko (hosted, free.app.nasiko.com)
- Agent `graph-sre-agent`, id `063f7919-0a84-4c0c-9adf-9ef2ac2a8a78`, currently v0.1.9 (direct mode, OpenAI embeddings graph), state may be parked.
- LLM config `my-openai` (openai/gpt-5-mini; embedding openai/text-embedding-3-small via secret `OPENAI_API_KEY`;
  `--embedding-model-override`) is **attached** to the agent.
- **CrewAI version (crewai branch):** the container has no writable dir at all, and `--writable` /
  "Persistent storage" is refused on Free. The image pre-creates CrewAI's dirs at build time (BUILD_NOTES.md item 8). Build logs:
  `GET /api/builds/<id>/logs` (Bearer token from `~/.nasiko/config.json`). The logs of a crash-looping
  pod came back empty.
- Quirks (all documented on `classic` README "Debugging a deploy"):
  - Builds `linux/amd64` → base image must be `node:22-trixie-slim` (Relate x86 lib needs glibc ≥2.39).
  - Runs as uid 65534 on a **read-only FS** → compile with esbuild to `dist/server.mjs`, run plain `node`; `chmod -R a+rX /app`.
  - Redeploys leave old deployments running and load-balance across versions → `nasiko stop` + `nasiko start` after redeploy.
    **In durable mode this also means competing workers on the same app id — mandatory.**
  - Agent may be `Stopped`/`parked`; chats don't wake it reliably → `nasiko start`.
  - `nasiko ps` lags; `nasiko deployments list` is the truth.
  - LLM config must be **attached** (`nasiko llm-config attach <agent> <cfg>`) — create alone does nothing; else free platform quota → 429.
  - Embeddings resolve separately (request model beats config unless `--embedding-model-override`). Moot without embeddings.
  - `nasiko logs` stamps lines with FETCH time, newest first → our server prefixes its own ISO timestamps.
  - `nasiko deploy -y` rewrites/re-sorts `AgentCard.json` and bumps version → restore formatting, keep only the version.
  - **`nasiko upload <dir>` zips the WHOLE directory incl. `.env` (API key!), node_modules, .git.** Always upload a
    `git archive --format=zip -o x.zip HEAD` zip. Server-side build of that zip works (v0.1.9, ~3m20s).
  - Builds can't be deleted individually (only `nasiko rm` the agent). "Build logs need a newer Open Runtime server" = hosted server older; harmless.
  - **Env vars / secrets in the web UI (confirmed by screenshots):**
    - Per agent: Agents → agent → **Settings → Secrets** (Name/Value → "Add or replace"). "The agent reads these as
      environment variables at runtime... Restart or redeploy the agent to apply a change." Overrides org secrets of the same name.
    - Org-wide: **Organization → Settings → Secrets**. Every agent you own gets them; `OPENAI_API_KEY` is already there,
      shown on the agent as "Inherited".
    - So the 4 `DAPR_*` values go in the agent's Secrets (or org Secrets if one Diagrid project serves all agents).
  - Agent page has **Try it** (chat), **Start**, **Stop**, Overview / Activity / Versions / Builds / MCP / Access / Settings / Details tabs.
  - "Import from GitHub" path: **still unconfirmed.** Ask the user, or use zip upload via Builds → "Deploy a new version".
  - Nasiko source is useful to read: `git clone --depth 1 https://github.com/Nasiko-Labs/nasiko` (llm-router/src/resolver, cli/src).

### Relate `relate serve` (for the Neo4j Browser section)
- Verified with local `relate` v1.0.1 on a copy of `data/orbital.rl`:
  `relate serve --database data/orbital.rl --read-only --bolt 7687 --http 7474 --auth neo4j:hackathon`
  → official neo4j-driver over `bolt://` and `neo4j://`: schema (`CALL db.schema.visualization()`), Path results hydrate as Paths,
  writes rejected, wrong password rejected; HTTP Query API v2 works.
- Use explicit `--auth user:pass` (default generated token is persisted as a file next to the DB → untracked file in data/).
- Relate docs: WebSocket on by default; Origin allowlist with auth on = loopback + `https://browser.neo4j.io` + `https://console.neo4j.io`.
  - **Confirmed by the user (screenshot, 2026-12-07):** a Neo4j Browser connected to `localhost:7687` and
    `CALL db.schema.visualization` rendered the full schema (9 labels, 46 relationship types).
    The exact browser variant/URL the user used isn't recorded; it looked like the current Neo4j Browser. Ask if documenting a URL.

## Plan (in order; prove the Nasiko path BEFORE stripping/rewriting)

1. `git switch -c simple` from `main` (done if this file exists on `simple`).
2. **Retrieval → full-text only**: `searchKnowledge` uses FULLTEXT `chunk_text` + mentions (drop vector + RRF + embed fallback);
   `build-graph.ts` drops embeddings + vector index + `:Meta.embedder`; delete `src/graph/embed.ts`; `npm run graph:build`;
   `npm run bench -- openai/gpt-5-mini@low` should stay ~5/5 on the blast-tool-equivalent questions (blast needs `blastRadius`, see 3).
3. Decide with user: merge the `blastRadius` tool from branch `blast-tool` (gets gpt-5-mini@low to 5/5). Likely yes for simple.
4. ✅ **DONE (2026-12-07): trace fix for durable**, in `src/runtime/trace.ts`, wired in `DurableRuntime`. Verified against the `default` project with a mock serving chat + embeddings: all 3 calls (model, embedding inside the searchKnowledge tool activity, model) carried the inbound trace id; before the fix they were MISSING. Original step text: Test with the mock harness: A2A request with a known `traceparent` → every
   `/chat/completions` call in the mock log carries that trace id. Judge from the mock log, not the answer.
5. **Missing DAPR vars must not crash-loop**: keep the server up and return the setup instruction as the A2A task error
   (shows in Nasiko's chat panel). Replace the current fail-fast `assertSidecarReachable` exit for the server path.
6. **Deploy durable to Nasiko**: DAPR_* as env, `DAPR_API_TOKEN` as a **secret**; `RUNNER=durable` default in the image;
   deploy via clean `git archive` zip (`nasiko upload x.zip --name graph-sre-agent --version 0.2.0`) or `nasiko deploy . -y`;
   then stop+start. Accept when: real question answered, no 403 in logs, workflow visible in Diagrid, spend in Nasiko.
7. **Restart test** (crash recovery on Nasiko) → decide README claim / traceparent-in-threadId.
8. **Strip** CLI-flow bits (they live on `classic`): `dev-catalyst*.yaml`, `scripts/durable-setup.sh`, durable:* scripts,
   direct runtime (only after 6 passes), llm-config CLI walkthrough, deploy troubleshooting table, bench:nasiko (maybe keep `bench`).
   Local dev = same 4 DAPR vars in `.env` (works without dev run).
9. **README rewrite** (UI-first): Diagrid console steps (project, agent/app id, copy endpoints + token) → Nasiko console steps
   (import from GitHub fork or upload zip, set env + secret, attach LLM config, start, chat) → "See the graph" (`relate serve` +
   browser.neo4j.io) → Speed vs quality (short) → Known limitations. **Get user screenshots for UI steps; don't infer.**
10. PR `simple` → `main`.

## Test harness (recreate in a scratch dir)

Mock OpenAI endpoint that logs `traceparent` and scripts one tool call:

```js
// mock-llm.mjs — node mock-llm.mjs  (port 9912)
import http from 'node:http';
http.createServer((req, res) => { let b=''; req.on('data', c => b += c); req.on('end', () => {
  console.log(`[mock] ${req.url} traceparent=${req.headers['traceparent'] ?? 'MISSING'}`);
  const j = JSON.parse(b || '{}'); const tool = (j.messages ?? []).some(m => m.role === 'tool');
  const message = tool ? { role:'assistant', content:'mock final answer' }
    : { role:'assistant', content:null, tool_calls:[{ id:'c1', type:'function', function:{ name:'searchKnowledge', arguments:'{"query":"orders stuck","k":2}' } }] };
  res.setHeader('content-type','application/json');
  res.end(JSON.stringify({ id:'x', object:'chat.completion', created:0, model:j.model, choices:[{ index:0, message, finish_reason: tool?'stop':'tool_calls' }], usage:{prompt_tokens:1,completion_tokens:1,total_tokens:2} }));
});}).listen(9912);
```

Durable server without dev run, Nasiko-like (token loaded into env, never printed):

```bash
npm run build
export DAPR_API_TOKEN=$(diagrid agent get graph-sre-agent -o json | python3 -c "import json,sys;print(json.load(sys.stdin)['status']['appIds'][0]['status']['apiToken'])")
DAPR_APP_ID=graph-sre-agent DAPR_GRPC_ENDPOINT=https://grpc-prj14647515.cloud.r1.diagrid.io:443 \
DAPR_HTTP_ENDPOINT=https://http-prj14647515.cloud.r1.diagrid.io:443 RUNNER=durable PORT=8041 \
OPENAI_BASE_URL=http://localhost:9912/v1 OPENAI_API_KEY=dummy MODEL=openai/gpt-4.1-mini \
NODE_OPTIONS="--require @opentelemetry/auto-instrumentations-node/register" OTEL_NODE_ENABLED_INSTRUMENTATIONS=http,undici,grpc \
OTEL_TRACES_EXPORTER=none OTEL_METRICS_EXPORTER=none OTEL_LOGS_EXPORTER=none node dist/server.mjs
# then:
curl -s localhost:8041/ -H 'content-type: application/json' -H "traceparent: 00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01" \
  -d '{"jsonrpc":"2.0","id":"1","method":"message/send","params":{"message":{"kind":"message","messageId":"m1","role":"user","parts":[{"kind":"text","text":"who owns checkout?"}]}}}'
```

Nasiko-runtime repro for images: `docker run --rm --platform linux/amd64 --read-only --user 65534 -e OPENAI_API_KEY=dummy <image>`.

## Working conventions with this user

- Verify empirically (run it, show evidence); report unverified parts plainly. Mask secrets in any output.
- Git: feature branch → commit → user pushes/merges, or push + `gh pr create` when asked. Commit trailer:
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; PR body ends with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`.
- Ask before outward-facing actions (deploys, uploads) unless the user already asked for them.
- Never upload or commit `.env`. The user's OpenAI key lives in `.env` (git-ignored).
