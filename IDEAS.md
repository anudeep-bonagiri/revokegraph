# Hack ideas

Starting points, roughly from a few hours to the whole weekend. Mix freely.

## Graph and GraphRAG (Relate)

- **LLM entity extraction.** `sre_agent/build_graph.py` links entities by exact string match. Replace it with an LLM pass that extracts entities *and new relationships* ("X caused Y", "action item owned by Z") from the postmortems.
- **Action items as first-class nodes.** Parse the `## Action items` sections into `(:ActionItem)-[:OWNED_BY]->(:Person)` nodes. Then ask "what's still open for the team that's on call tonight?"
- **Hybrid search.** Add embeddings and a vector index in `build_graph.py`, then fuse them with full-text in `search_knowledge` (Relate can do it server-side with `SEARCH … COMBINE (…) USING WRRF`). Show a paraphrase full-text misses ("customers billed twice" vs "charged twice"), and benchmark.
- **Graph-native agent memory.** Write each conversation into a *second*, writable `.rl` (`(:Thread)-[:ASKED]->(:Question)-[:CITED]->(:Chunk)`), so agents remember what they looked at. The knowledge graph stays read-only. On Nasiko the only writable place is `/dev/shm` (memory-backed, gone on restart): keep the `.rl` there only while you edit it, and save what must last somewhere durable, such as a Diagrid state store.
- **Bring your own domain.** Point it at your company's docs, a GitHub repo's issues and PRs, a conference schedule, or a recipe book. Anything with text *and* relationships works.
- **Text2Cypher eval.** How often does `run_cypher` get it right first time? Add few-shot examples from `describe_graph`, or a self-repair loop.

## Agents (CrewAI)

- **Multi-agent triage.** Have a *router* agent call specialist agents (dependency analyst, postmortem historian, on-call pager) over A2A each its own durable CrewAI agent.
- **Structured output.** Return an `IncidentBrief` Pydantic model (suspected root cause, blast radius, runbooks, people to page) instead of prose. Render it in a UI.
- **Human in the loop.** Add a `page_on_call` tool that requires approval: Nasiko's `ask` tool rules, or a durable workflow that waits for an external approval event.
- **Live signals.** Add a tool that fakes or streams metrics (like the Diagrid quickstart's `checkServiceHealth`). The agent then correlates live symptoms with historical incidents in the graph.

## Durable execution (Diagrid / Dapr)

- **Long-running investigations.** Make a turn that takes minutes: fan out over every impacted service, wait for (simulated) health checks, then summarise. Kill it halfway and show it resuming.
- **Scheduled agents.** A nightly workflow that reads the graph and posts "top 3 reliability risks this week".
- **Durable incident response.** Model the INC-104 action item ("durable workflows for order lifecycle") as an actual Dapr workflow the agent can kick off and monitor.
- **Stream the rest after a crash.** `GetTask` already hands a resumed turn's answer back (`sre_agent/get_task.py`). Add `tasks/resubscribe` so a reconnecting client watches the remaining steps live, and keep conversation history in Nasiko's or Diagrid's state store so the agent can run more than one replica.
- **Cancellation.** Wire A2A `CancelTask` to terminate the Dapr workflow instance (`sre_agent/server.py` → `cancel`).

## Platform (Nasiko)

- **Agent marketplace.** Deploy three agents with different specialties and let Nasiko's routing engine choose between them. Which questions does it route wrong?
- **Cost-aware agents.** Use Nasiko's per-agent cost attribution to compare models on the same question set.
- **MCP plus graph.** Grant the agent a GitHub toolkit through Nasiko's MCP gateway. It can then open an issue for an action item it found in the graph.
- **Relate over MCP.** `relate serve --mcp 7475` exposes the graph as an MCP server. Register it as a Nasiko connector and compare it with the hand-written tools.

## Wild cards

- **Chaos pizza.** An agent that *generates* new plausible incidents, writes postmortems, and grows the graph. A second agent has to diagnose them.
- **Graph diffing.** Build `.rl` snapshots per week and have the agent explain what changed in the architecture.
- **Voice on-call.** Speech in, A2A to the agent, a spoken incident brief out.
