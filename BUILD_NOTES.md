# Build notes: Mastra (TypeScript) → CrewAI (Python)

What we hit while porting the starter to CrewAI, and what we did about each one.
Branch `crewai`. All dates are 2026-12-07.

## Why it became a Python port

CrewAI is Python-only. Every other piece has a Python package at the same level:

| Piece | Package | Notes |
| --- | --- | --- |
| Agent | `crewai` 1.15.50 | One `Agent` with `@tool` functions. |
| Durable execution | `diagrid[crewai]` 0.5.5 | `DaprWorkflowAgentRunner`: each LLM call and each tool call is a Dapr workflow activity. It takes one `Agent` + `Task`, not a `Crew`, so multi-agent crews would not get per-step durability. |
| Graph | `relate-db` 1.5.0 | Same version as the npm `@relate/relate` we used. Opens the existing `data/orbital.rl` unchanged. |
| A2A | `a2a-sdk[http-server]` 1.4.0 | Serves v1.0 and v0.3 method names on one endpoint (`enable_v0_3_compat=True`). |

Python 3.12 is pinned: `crewai` and `diagrid` both require < 3.14.

## Problems and fixes

### 1. The `traceparent` header is lost in durable mode (Nasiko 403s)

**Hit:** Nasiko's LLM router rejects any LLM call without the inbound A2A request's
W3C `traceparent`. In durable mode the LLM call runs in a Dapr activity on a worker
thread, so the request context is gone. This is the same problem the TypeScript
version had.

**Did:** `sre_agent/trace.py` puts the trace id and span id into the **workflow
instance id** when a turn starts (`sre-<context>-t<trace>s<span>f<flags>-<rand>`).
We register our own wrapper under Diagrid's activity name `call_llm_activity`. The
wrapper reads the traceparent back out of `ctx.workflow_id`. `sre_agent/llm.py`
wraps `litellm.completion` once and adds it as `extra_headers`. Nothing is held only
in memory, so an activity that resumes after a restart still sends the header.

**Verified:** using the mock LLM and the `default` Catalyst project, both
`/chat/completions` calls carried the exact inbound trace id.

### 2. Diagrid's LLM activity passes nothing but the model name

**Hit:** `call_llm_activity` calls `litellm.completion(model, messages, tools)` and
nothing else. It sends no base URL, no key and no reasoning effort, so Nasiko's
injected `OPENAI_BASE_URL` would have been ignored.

**Did:** the same `litellm.completion` wrapper adds `api_base`/`api_key` (from
`OPENAI_BASE_URL`/`OPENAI_API_KEY` or `OLLAMA_ENDPOINT`). It also adds
`reasoning_effort` (only for gpt-5 and o-series models).

### 3. Re-registering the activity name fails

**Hit:** after calling `super()._register_workflow_components()`, registering our
wrapper raised `A 'call_llm_activity' activity already exists`.

**Did:** we override `_register_workflow_components` fully: Diagrid's workflow, our
LLM wrapper, and Diagrid's tool activity.

### 4. Relate handles are bound to one thread

**Hit:** `relate.Database` raises `WrongThread` when used from a thread other
than the one that opened it. Dapr runs activities on worker threads.

**Did:** `sre_agent/db.py` opens one read-only handle per thread (`threading.local`).

### 5. How the runner calls tools

**Hit:** the runner calls `tool._run(**model_args)` directly. Pydantic defaults are
not applied, and a non-string result becomes `str(dict)`.
`from __future__ import annotations` also broke CrewAI's generated argument schema
(`Run_Cypher is not fully defined`).

**Did:** every optional tool argument has a Python default, every tool returns a JSON
string, and `tools.py` doesn't use the future import.

### 6. Conversation history

**Hit:** `runner.run_async` builds messages from the task alone, so there are no
follow-ups.

**Did:** `DurableAgent.ask` schedules `agent_workflow` itself, with the history for
the A2A `contextId` plus the new message (last 6 turns, kept in memory).

### 7. Dependency clash: OpenTelemetry

**Hit:** `ImportError: cannot import name 'LoggingHandler' from 'opentelemetry.sdk._logs'`.
`dapr-agents` (pulled in by `diagrid`) uses an API that `opentelemetry-sdk` 1.46 removed.

**Did:** we pinned `opentelemetry-sdk<1.46` and `dapr-agents>=1.2.0` in `pyproject.toml`.

### 8. CrewAI writes under HOME at import time (read-only filesystem)

**Hit:** importing CrewAI creates directories under HOME (tracing-consent file, a
credentials key in `crewai_core/token_manager.py`, and others). On a read-only
filesystem the import crashes. `CREWAI_TRACING_ENABLED=false` alone doesn't stop it.

**Did:** `sre_agent/__init__.py` checks HOME before CrewAI loads. If HOME isn't
writable, it moves HOME to the first writable dir of `$TMPDIR`, `/tmp` or `/dev/shm`.
If none is writable, it logs a warning. CrewAI telemetry and tracing are off by
default. Nasiko's open-source runtime gives read-only containers a `/tmp` tmpfs. The
hosted Kubernetes setup isn't in the open-source repo; `nasiko upload --writable` is
the fallback.

**Verified:** locally with a read-only HOME and a writable TMPDIR. Not yet verified on Nasiko.

### 9. Missing Catalyst connection shouldn't crash-loop

**Did:** the server starts anyway (`/healthz` reports `"durable": false`). Every
A2A task fails with the setup instructions, so they show up in Nasiko's chat panel.

### 10. Nasiko build ran out of disk

**Hit:** the first server-side build failed while exporting the image:
`ResourceExhausted ... no space left on device`. The failing file was
`/root/.cache/uv/.../lancedb/_lancedb.abi3.so`.

**Did:**
- `UV_NO_CACHE=1` in the Dockerfile. uv's download cache had been copied into the
  image, roughly doubling its size.
- `[tool.uv] override-dependencies = ["lancedb; sys_platform == 'never'"]` drops
  lancedb and pyarrow (about 300 MB). CrewAI only uses them for built-in memory/RAG,
  which this agent doesn't use. Remove the override if you add CrewAI memory.
- Python dependencies went from about 850 MB to 540 MB. The benchmark still scored full marks.
- We didn't trim further. litellm, grpc and the provider SDKs that `dapr-agents`
  pulls in (anthropic, mistralai, huggingface-hub) are used by Diagrid's runner.

To read build logs when the CLI doesn't show them:
`GET https://<nasiko>/api/builds/<build_id>/logs` with the CLI token from
`~/.nasiko/config.json` (Bearer auth).

### 11. Local Docker unavailable

Docker Desktop on this machine requires an org sign-in, so the image couldn't be
built or tested locally. We used Nasiko's server-side build (`nasiko upload <zip>`)
instead. If you have Docker, reproduce Nasiko's runtime locally:
`docker run --rm --platform linux/amd64 --read-only --user 65534 -e OPENAI_API_KEY=dummy <image>`

### 12. Old workers on the same app id

Two leftover TypeScript test servers were still connected as workers for
`graph-sre-agent`. Any process that registers a worker under the same Catalyst app
id competes for its workflows. Stop old local runs and old Nasiko deployments
(`nasiko stop` + `nasiko start` after a redeploy) before testing.

## Good news

- **The agent registers with Catalyst now.** The Python SDK writes
  `agents:default:graph-sre-agent` (framework CrewAI) to the project's
  `agent-registry` store. The TypeScript SDK never did this, which is why the agent
  page said "Waiting to register".
- **Benchmark:** `uv run bench` with gpt-5-mini at low reasoning effort scores **5/5**
  in about 65 s. The run includes the `blast_radius` tool ported from the `blast-tool`
  branch; without it the score was 4.6/5.
- The Python graph build gives the same graph as the TypeScript one: the same
  label and relationship counts, and 166 `MENTIONS`.

## Still to verify on Nasiko

- [ ] The trimmed build succeeds.
- [ ] The container starts on the read-only filesystem (item 8).
- [ ] A real question gets an answer, with no 403 in `nasiko logs`.
- [ ] The workflow shows up in Catalyst under Monitor → Workflows, and the Agents
      page no longer says "Waiting to register".
- [ ] Crash recovery: restart mid-turn and watch the resumed activities.
