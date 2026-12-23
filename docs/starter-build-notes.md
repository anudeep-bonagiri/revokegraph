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

**Verified:** using the mock LLM and the `default` Diagrid project, both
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

**Did (first try):** move HOME to a writable temp dir if HOME isn't writable.
That wasn't enough on Nasiko. v0.2.0 built fine, then went into
**CrashLoopBackOff** with no logs (the logs API returns nothing for the crashed pod).

**Reproduced locally** with macOS `sandbox-exec` denying every file write.
CrewAI's dependency `portalocker` calls `tempfile.gettempdir()` at import time, and
that call raises `No usable temporary directory found` when nothing is writable.
With only a temp dir writable, a full durable turn works, traceparent included.
So **CrewAI needs at least one writable directory**, and Nasiko's default agent
container evidently has none.

*Correction from Nasiko (2026-12-09):* the root filesystem is read-only and there's no `/tmp`, but
**`/dev/shm`** (a memory-backed tmpfs) is always writable. It's RAM: it counts against the
container's memory and is gone on restart. `_readonly_fs_guard` already tries `/dev/shm` before
the build-time fallback below; we never logged which branch ran on Nasiko.

**Did (second try, v0.2.1):** redeploy with `nasiko upload --writable`. **Nasiko refused it:**
`Writable agents are not on Free. Upgrade to Individual to run writable agents.`
Hackathon participants will be on Free, so the agent must run with **nothing writable**.

**Did (fix, v0.2.2):**
- `mkdir(parents=True, exist_ok=True)` succeeds on a read-only filesystem when the
  directory already exists. So the **Dockerfile imports the agent once at build time**,
  with the runtime `HOME=/app/.home` and `CREWAI_STORAGE_DIR=graph-sre-agent`, and CrewAI
  creates exactly the directories it wants inside the image.
- `sre_agent/__init__.py` uses the first writable dir if there is one. Otherwise it
  sets `HOME=/app/.home` and `tempfile.tempdir`/`TMPDIR=/app/.home/tmp`.
  `gettempdir()` returns `tempfile.tempdir` without testing it, which gets
  portalocker past its import.
- **Gotcha: the writable setting sticks.** After the refused `--writable` upload, the agent
  stayed marked writable, so a plain `nasiko upload` (v0.2.2) was refused the same way.
  The CLI has no flag to turn it off. The upload API does, and so does the web UI's
  **Persistent storage** switch: `POST /api/agents/upload` with the multipart field
  `writable=false`. So don't try `--writable` on Free.
- Side effect: the build-time import generates `crewai/credentials/secret.key` in the
  image. It is CrewAI's local key for CrewAI+ logins, and this agent never uses it.
- **Verified locally** under `sandbox-exec` with every write denied: the server starts,
  and a full durable turn through Diagrid completes with the traceparent on both LLM calls.

Repro command (all writes denied, with an optional writable dir):
`sandbox-exec -p '(version 1)(allow default)(deny file-write* (subpath "/"))(allow file-write* (literal "/dev/null"))' .venv/bin/serve`

### 9. Missing Diagrid connection shouldn't crash-loop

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

### 12. Old workers on the same app id (it bit us twice)

Two leftover TypeScript test servers were still connected as workers for
`graph-sre-agent`. Any process that registers a worker under the same Diagrid app
id competes for its workflows. Stop old local runs and old Nasiko deployments
(`nasiko stop` + `nasiko start` after a redeploy) before testing.

**Seen for real:** while testing locally with `nasiko chat http://localhost:...`, the
*deployed* agent's logs showed it running workflows for the local session. Both connected
as `graph-sre-agent` to the same Diagrid project, and whichever worker is free takes the
next step. During a workshop, either use a separate Diagrid agent (app id) for local runs,
or stop the deployed agent while testing locally.

### 13. Nasiko's chat client mixes A2A versions

**Hit:** v0.2.2 ran on Nasiko, but every chat failed with
`params.message.role Input should be 'agent' or 'user' [input_value='ROLE_USER']`.
`nasiko chat` (and so, presumably, the web UI's Try it) sends the **v0.3 method name**
`message/stream` with a **v1.0 body**: `A2A-Version: 1.0`, `role: "ROLE_USER"`, and parts
like `{"text": ...}` without `kind`. The Python `a2a-sdk` routes by method name to its
strict v0.3 adapter, which rejects the v1.0 role. The TypeScript SDK had accepted it.

**Did:** `NasikoCompat` in `sre_agent/server.py` is a small ASGI middleware. When the body
is v1.0-shaped (role starts with `ROLE_`), it renames `message/send` → `SendMessage` and
`message/stream` → `SendStreamingMessage` before the SDK sees the request. Plain v0.3
requests are untouched.

**Oddity:** v0.2.3 had this fix, was the only running deployment and the active
version, yet Nasiko chats still hit the strict adapter. v0.2.4 only added a diagnostic
log line, and it worked on the first try. The diagnostic never fired, so the request was
rewritten. Most likely the v0.2.3 chats were still served by the previous pod right after
`stop`/`start`. We didn't prove it. **If a fix seems not to take, redeploy, wait a minute,
and check the logs' `Started server process` time against your chat.**

**How we found it:** point `nasiko chat http://localhost:<port> "hi"` at a tiny server
that prints the JSON-RPC body. `nasiko chat` against a local `uv run serve` is the
quickest end-to-end check of the A2A path, and it sends its own `traceparent`.

### 14. Testing tips we learned the hard way

- `nasiko logs` and the logs API return **nothing** for a pod that crashes at startup.
  Reproduce locally instead (item 8's `sandbox-exec` command, or `docker run --read-only`).
- `nasiko upload` without `--version` uses `AgentCard.json`'s version. Bump it per deploy,
  so the Versions/Builds tabs tell attempts apart.
- A fresh deploy can be *Pending* for a minute or two while the ~540 MB image is pulled.
  Chats get `503 agent workload is not running` until then.

### 15. Stop and Restart don't interrupt a question: they drain it

**Hit:** to test crash recovery we ran `nasiko restart`, and later `nasiko stop`, a few
seconds into a long question. Both times the *same* process finished the question.
`restart` didn't even replace the container (restart count 0, same `Started server process`
time). After `stop`, the workflow completed 12 s later, before the new container existed.
Kubernetes sends SIGTERM, and uvicorn stops taking new requests but waits for in-flight ones,
and the in-flight request *is* the question. That's good behaviour, but it isn't a crash.

**Did:** an opt-in **crash demo** in `sre_agent/durable.py`. With `CRASH_DEMO=1` (an agent
secret on Nasiko), a question containing `#crash` hard-kills the process with `os._exit(1)`,
like an OOM kill, during its first tool call. Only the process that *started* that question
crashes, so the restarted process resumes the workflow instead of crashing again.

**Verified locally:** while the process was dead the workflow sat at `RUNNING`. A fresh
process with no request picked it up and completed it with the right answer, in 2 iterations
in total, so the LLM call that finished before the crash wasn't repeated. The original
caller's connection dies with the process. The answer shows up in the Diagrid Console
(workflow output), not in the chat.

**On Nasiko (v0.2.5, `CRASH_DEMO=1`):** `#crash` killed the process and the chat got
`Peer disconnected`. Diagrid resumed the workflow, and its tool calls ran, but the next LLM
call failed 3 times and the workflow ended **FAILED** after 31 s:
`traceparent does not resolve to a live flow (trace_id a8c4c5e9…)`.
The header was right: same trace id, carried through the crash by `trace.py`. But **Nasiko's
router only serves LLM calls for a flow that is still live, and the flow ends when the
original A2A request's connection drops.** So on Nasiko, durability saves the work done so
far, but it can't finish the question with Nasiko's router after a crash. This was the "open
risk" noted at the start of the port, now confirmed.

**Did (v0.2.6): "say *continue*".** Any new message in the same conversation opens a new
live flow for the same user and session. So (`sre_agent/recovery.py`):
- When the router refuses a resumed LLM call for a dead flow, the activity **waits**
  (`RECOVERY_WAIT_SECONDS`, default 900) for a newer `traceparent` from the same session,
  then retries under it.
- The server records each request's `traceparent` per session. If a question from that
  session is waiting, the new request **attaches** to that workflow and returns
  "↻ Recovered after a restart … finished from its last checkpoint", instead of starting a
  new question.
- Attribution stays strict: same user, same session, a live flow the agent is part of.
- Verified locally with a mock router that refuses dead flows (`200 A` → crash →
  `403 A`, waits → "continue" → `200 B` → recovered answer, 2 iterations, nothing redone).
- The state is in process memory, which is enough for one replica because the resumed
  activity and the next message land on the same restarted process. With several replicas,
  keep it in a Diagrid state store.
- A cleaner fix belongs in Nasiko (a resume path like HITL's). We filed a report.
- **Verified on Nasiko (v0.2.6, 2026-12-08):** `#crash` at 18:08:22 → `Peer disconnected`.
  By 18:08:51 the restarted container had resumed the workflow, and the LLM call got
  `403 … does not resolve to a live flow`, so the activity waited. "continue" in the same session
  at 18:09:23 → `turn attach` → `resuming … under a new live flow` → `turn done iterations=2`.
  The chat got "↻ Recovered after a restart. Your earlier question (…) was finished from its
  last checkpoint" plus the correct blast-radius answer, 8 s after "continue". Nothing was redone.
- **Verified in the web UI (v0.2.6, 2026-12-08):** Try it with a `#crash` question showed
  "The connection to the agent was lost before it finished replying… ended this turn as
  failed" (buttons: Refresh status, Run again, Agent logs). The Diagrid Console showed the
  resumed `call_llm_activity` in progress. Typing "continue" in that chat 7.3 min later
  returned "↻ Recovered after a restart…" plus the correct answer. The Diagrid graph:
  `call_llm_activity` 1.37 s → `execute_tool_activity` 37 s (killed, then re-run) →
  `call_llm_activity` 7.31 min (waiting) → end. Nothing tells the user to type "continue",
  so the README and the demo must say it. ("Run again" is untested: it may resend the
  question in the same chat, which would work too.)
- **Nasiko appends context to user messages:** the quoted question included "Current date
  and time: … Use it to work out relative dates…", added by Nasiko's proxy
  (`server/src/current_time.rs`). The recovered-answer text and our history store it too.
- **The web UI's conversation id is a bare UUID** (e.g. `f6f09e8e-646a-…`). The CLI uses `ses_…`.
  Either way it's the message's `contextId`, and the proxy only mints one when it's missing.
- The Diagrid Console offers **"Rerun from this event"** on a workflow step.
- **UX gotcha:** `nasiko chat` doesn't make a `--new` chat that crashed the "current"
  conversation, so a plain `nasiko chat -a graph-sre-agent "continue"` went to the *previous*
  conversation. Use `--session-id <crashed session>`. The web UI's Try it stays in the chat you
  typed in (not yet tested after a crash).
- `nasiko deployments ls` still showed restart count 0 after the crash, so don't rely on it
  to see crashes.

**Another gotcha from testing this:** right after `nasiko stop`, a pod that is still
terminating can keep taking Diagrid workflow work for a while. A local test on the same app
id got its activities run by that pod, which called Nasiko's real router. Wait a few
minutes after stopping, or use a separate Diagrid agent (app id) for local tests.

### 16. Same-turn crash recovery needs Nasiko's new release (2026-12-09)

**Free still refused resumed flows on 2026-12-09.** We deployed a build without the "continue"
fallback to free.app.nasiko.com and crashed it twice with `CRASH_DEMO=1`:
- **CLI** (`nasiko chat --new "#crash …"`, 22:11:47 UTC): the restarted container resumed the
  workflow, and its next LLM call (original trace id `691d492e…`) got
  `403 traceparent does not resolve to a live flow` on all 3 attempts, 22:12:16–22:12:20.
  The Diagrid Console showed `call_llm_activity` (3 retries) in red → end.
- **Try it** (22:15:47): the same. `resumed workflow=…` at 22:16:28, the interrupted tool call re-ran,
  then 403 on all 3 LLM attempts (trace `884ecf4c…`), 22:16:29–22:16:33.
- For 20 minutes after the crash the agent received **no requests**: no `GetTask`, no resend.
  On that release Nasiko's chat didn't ask the agent for the task. "Refresh status" only reloads
  the chat Nasiko has stored (`invalidateChat` in `ui/shared/features/src/chat/SessionView.tsx`).

**Nasiko's fix and PR #6.** Nasiko said the fix was merged but not yet in production. It isn't a
looser router: for agents that declare the A2A extension `urn:nasiko:a2a:resumable-tasks:v1`, the
platform keeps the chat stream and the flow open when the reply is cut by a restart, and polls
`GetTask` (for up to about 3 minutes) until the agent reports the task finished. So the resumed LLM
calls happen under a flow that is still live. PR #6 (from Nasiko) opts the agent in: the card
extension, tasks in Nasiko's agent-state store (`nasiko_state.py`, `NASIKO_STATE_URL`), and
`get_task.py`, which answers `GetTask` from the workflow. It was verified on a Nasiko enterprise
cluster with the new release. An agent that doesn't declare the extension gets the old behaviour,
which is why simply removing the "continue" fallback can't work.

**v0.4.0 on Free (main + PR #6 + request logging, 2026-12-10 03:41 UTC): the fallback works, same-turn
recovery isn't live yet.**
- At startup: `nasiko_state: task state is kept in the platform state API`, so **Free does inject
  `NASIKO_STATE_URL`** and tasks are stored by the platform.
- A normal question answered in 7 s (2 iterations).
- `#crash If redis-sessions goes down…` from the CLI at 03:41:17 → `Peer disconnected` at 03:41:21.
  The platform didn't hold the stream open. The new container started at 03:41:46, resumed the
  workflow, and at 03:41:48 the router refused it as a dead flow, so the activity waited. Nasiko
  sent **no `GetTask`** in the next 3 minutes. Nasiko's release is still not on Free.
- "continue" with `--session-id` at 03:45:03 → `turn attach` → `resuming … under a new live flow` →
  `turn done iterations=2` at 03:45:10. It returned the correct blast-radius answer, including the
  INC-103 history, and nothing was redone.

**Nasiko's release reached Free on 2026-12-10, but the old agent didn't benefit.** Test at 23:29 UTC (v0.4.0,
Try it): the router still refused the resumed call as a dead flow, the chat sent **no `GetTask`** (not
even on Refresh status), and "continue" at 23:36:08 recovered the answer at 23:36:16. That agent had been
created long before the release. Later the same night it was gone from the account, and `nasiko
upload` created a **new** agent with the same name and no secrets.

**Same-turn recovery verified on Free (v0.4.1 = main + PR #6, new agent, 2026-12-11 04:28 UTC).**
`#crash` "Orders are stuck in 'preparing' again…" in Try it: the process died during its first tool
call, a new container started at 04:28:01 and re-ran `search_knowledge`, the resumed LLM calls were
**accepted** (no `live flow` 403 in the logs), and at 04:28:14 `turn collected … (finished after a
restart)` / `turn done iterations=3`. That line only appears when Nasiko polls `GetTask` and the
workflow has finished. The answer appeared in the same chat turn, and nothing had to be typed. The
user couldn't tell from the chat that it had crashed. Workflow:
`sre-53c88821_5e7d_40b0_8bcd_646c121537ec-t4d5677d0e5067addb8c0cd1da88f195bs9003fd8cfa753dcef01-6bfb5a98`.
Our best guess at why the old agent didn't recover: the platform keeps the flow open only for agents
it has registered as resumable, and the old one predated the release. If an agent doesn't recover in
the same turn, a fresh agent (or asking Nasiko to re-register it) is worth trying.

**Gotcha: CLI by name after an agent is recreated.** With the old `graph-sre-agent` gone and a new one
of the same name, `nasiko stop graph-sre-agent` / `start` returned **403 "you don't have permission
to do this"** (`/api/containers/graph-sre-agent/stop`). By id (`nasiko stop <agent-id>`, from
`nasiko agents ls`) it worked. Secrets added after a start only apply after a restart, so this is
easy to mistake for missing secrets.

**Request logging.** Every JSON-RPC request is logged with its method and ids, never content:
`a2a <method> task=… context=… message=…`. After a `#crash`, the logs show whether Nasiko polls
`GetTask` for the task.

Nasiko's public repo (Nasiko-Labs/nasiko) has the web UI and server source, but it's a mirror
synced from a private repo, so new fixes show up there late.

### 17. OpenAI shut down gpt-5-mini (2026-12-11)

**Hit:** chats failed with `litellm.NotFoundError … Upstream LLM error: provider returned 404 … The model
gpt-5-mini has been deprecated`, from Nasiko's router (the attached LLM config still said `gpt-5-mini`).
OpenAI's deprecations page lists `gpt-5-mini` shutting down on 2026-12-11, replaced by `gpt-6.1-terra`.

**Checked first:** `gpt-6.1-terra`'s model page says "Tool calling requires the Responses API", and
Diagrid's runner uses Chat Completions through LiteLLM. Calling it directly with LiteLLM (Chat Completions,
one tool) worked: it returned the tool call in 2.6 s with `reasoning_effort=low`, 1.9 s without.
gpt-6.x accepts `none, low, medium, high, xhigh, max` (no `minimal`).

**Did:** the default `MODEL` is `openai/gpt-6.1-terra`. Reasoning effort is now also sent to `gpt-6*`, and
`xhigh`/`max` are accepted. README, `.env.example` and the CLI example are updated. **On Nasiko, update
the LLM config too** (`nasiko llm-config update my-openai --model gpt-6.1-terra`): the router uses
the config's model, not ours. Not benchmarked yet with `uv run bench`.

**Then hit (v0.4.2 on Nasiko):** `litellm.BadRequestError: LLM Provider NOT provided … You passed
model=gpt-6.1-terra`. CrewAI strips the provider prefix (`openai/gpt-6.1-terra` → `gpt-6.1-terra`,
provider `openai`), and Diagrid's LLM activity passes that bare name to LiteLLM. LiteLLM infers the
provider only for models in its bundled list: `gpt-5-mini` is in it (so this never showed),
`gpt-6.1-terra` isn't. **Did (v0.4.3):** the `litellm.completion` wrapper (`llm.with_provider`) puts the
configured provider back on a bare model name. Checked with a real call: a bare `gpt-6.1-terra` through
the wrapper returns the tool call.

## Good news

- **The agent registers with Diagrid now.** The Python SDK writes
  `agents:default:graph-sre-agent` (framework CrewAI) to the project's
  `agent-registry` store. The TypeScript SDK never did this, which is why the agent
  page said "Waiting to register".
- **Benchmark:** `uv run bench` with gpt-5-mini at low reasoning effort scores **5/5**
  in about 65 s. The run includes the `blast_radius` tool ported from the `blast-tool`
  branch; without it the score was 4.6/5.
- The Python graph build gives the same graph as the TypeScript one: the same
  label and relationship counts, and 166 `MENTIONS`.

## Still to verify on Nasiko

- [x] The trimmed build succeeds (v0.2.0, build `19358015`).
- [x] v0.2.2 starts on Nasiko Free with no writable dir (item 8): running, 0 restarts. v0.2.0 crash-looped, and `--writable` was refused on Free.
- [x] v0.2.4 on Nasiko Free: "If redis-sessions goes down…" answered correctly through
      `nasiko chat -a graph-sre-agent` (Nasiko proxy + LLM router). Logs show `traceparent=yes`
      and no 403. The workflow is `COMPLETED` in Diagrid (13 s, 2 LLM iterations).
- [x] The workflow exists in Diagrid (checked via the workflow API).
- [x] Diagrid Console (user's screenshots): the agent is **registered** (role, goal, tools, model,
      max iterations), its **Agent workflows** are listed, and a run's **Graph** shows
      `call_llm_activity` and `execute_tool_activity` steps through to `end`.
- [x] Nasiko **Try it** (user's screenshot): "who is on call for all of the various teams?"
      was answered correctly for all 5 teams in 15.6 s.
- [x] Crash recovery locally: resumes and completes (item 15).
- [x] Crash recovery on Nasiko with "continue" (v0.2.6, item 15). Without "continue", the
      resumed question can't finish on the router.
- [x] Crash + "continue" in the web UI's Try it (item 15).
- [x] Without the fallback, Free (2026-12-09) still refused resumed flows from the CLI and Try it (item 16).
- [x] Same-turn crash recovery (PR #6) on **Free** (v0.4.1, new agent, 2026-12-11): `#crash` in Try it,
      nothing typed, answer in the same turn, `turn collected` in the logs (item 16).
      (Free does inject `NASIKO_STATE_URL`: confirmed with v0.4.0, item 16.)
- [x] v0.4.0 on Free: a crash, then "continue", recovers the answer (item 16).
