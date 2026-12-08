"""Durable execution: the CrewAI agent as a Dapr workflow on Diagrid.

Diagrid's `DaprWorkflowAgentRunner` turns the agent loop into a workflow: every
LLM call and every tool call is a workflow activity whose result is
checkpointed, so a turn survives a crash and resumes where it stopped. Each
turn shows up in the Diagrid Console under Monitor -> Workflows.

Connection: set the 4 values from the Diagrid Console (Agents -> your agent ->
Authentication details): DAPR_APP_ID, DAPR_GRPC_ENDPOINT, DAPR_HTTP_ENDPOINT,
DAPR_API_TOKEN. No local sidecar or `diagrid dev run` needed.

What we add on top of Diagrid's runner:
  - conversation history per A2A contextId (in memory; persisting it is a riff)
  - the inbound `traceparent` carried into the LLM activity (see trace.py)
"""

import asyncio
import logging
import os
from typing import Any

from diagrid.agent.crewai import (
    AgentWorkflowInput,
    AgentWorkflowOutput,
    DaprWorkflowAgentRunner,
    Message,
    MessageRole,
    TaskConfig,
)
from diagrid.agent.crewai import workflow as crewai_workflow

from . import llm, recovery, trace
from .agent import AGENT_NAME, EXPECTED_OUTPUT, create_agent

log = logging.getLogger("sre_agent.durable")

REQUIRED_ENV = ("DAPR_APP_ID", "DAPR_GRPC_ENDPOINT", "DAPR_HTTP_ENDPOINT", "DAPR_API_TOKEN")
TURN_TIMEOUT_SECONDS = int(os.environ.get("INVOKE_TIMEOUT_SECONDS", "300"))
HISTORY_TURNS = 6


def missing_env() -> list[str]:
    return [k for k in REQUIRED_ENV if not os.environ.get(k)]


SETUP_HINT = (
    "Durable mode needs your Diagrid connection. In the Diagrid Console open "
    "Agents -> {agent} -> Authentication details and copy the values into these environment "
    "variables (on Nasiko: the agent's Settings -> Secrets, then restart): {missing}."
)


def call_llm_with_trace(ctx: Any, input_data: dict[str, Any]) -> dict[str, Any]:
    """Diagrid's LLM activity, run with the turn's traceparent in scope.

    If Nasiko's router refuses the call because the turn's flow has ended (the
    process crashed and the original request is gone), wait for a new request
    in the same conversation and retry under its live flow (see recovery.py).
    """
    tp = trace.traceparent_from_workflow_id(ctx.workflow_id)
    session = trace.session_from_workflow_id(ctx.workflow_id)
    for _ in range(3):
        try:
            with trace.activity_scope(tp):
                return crewai_workflow.call_llm_activity(ctx, input_data)
        except Exception as e:
            if recovery.DEAD_FLOW not in str(e) or not session:
                raise
            log.warning(
                "flow for workflow=%s has ended; waiting up to %ss for a new message in this conversation",
                ctx.workflow_id, int(recovery.RECOVERY_WAIT_SECONDS),
            )
            new = recovery.wait_for_live_traceparent(session, ctx.workflow_id, tp)
            if not new:
                raise
            log.info("resuming workflow=%s under a new live flow", ctx.workflow_id)
            tp = new
    raise RuntimeError(f"workflow {ctx.workflow_id}: no live flow after 3 attempts")


# ---------------------------------------------------------------- crash demo
# CRASH_DEMO=1 plus "#crash" in a question kills this process (os._exit, like an
# OOM kill or a lost node) during that question's first tool call. Only the
# process that STARTED the question crashes, so after the platform restarts the
# container, the new process resumes the workflow from its last checkpoint:
# completed LLM calls aren't repeated, and the answer appears in the Diagrid
# Console. (The original caller's connection dies with the process.)
CRASH_DEMO = os.environ.get("CRASH_DEMO", "").lower() in ("1", "true", "yes")
_started_here: set[str] = set()  # workflow ids whose turn began in this process


def execute_tool_maybe_crash(ctx: Any, input_data: dict[str, Any]) -> dict[str, Any]:
    if CRASH_DEMO and ctx.workflow_id in _started_here:
        log.warning("CRASH_DEMO: killing the process mid-question (workflow=%s)", ctx.workflow_id)
        logging.shutdown()
        os._exit(1)
    return crewai_workflow.execute_tool_activity(ctx, input_data)


class Runner(DaprWorkflowAgentRunner):
    def _register_workflow_components(self) -> None:
        # Diagrid's registration, with our wrapper in place of its LLM activity
        # under the same name, so the workflow's call_activity() lands here.
        rt = self._workflow_runtime
        rt.register_workflow(crewai_workflow.agent_workflow, name=self.workflow_name)
        rt.register_activity(call_llm_with_trace, name="call_llm_activity")
        rt.register_activity(execute_tool_maybe_crash, name="execute_tool_activity")


class DurableAgent:
    def __init__(self) -> None:
        self._runner: Runner | None = None
        self._histories: dict[str, list[Message]] = {}

    def start(self) -> None:
        missing = missing_env()
        if missing:
            raise RuntimeError(SETUP_HINT.format(agent=AGENT_NAME, missing=", ".join(missing)))
        llm.install()
        self._runner = Runner(agent=create_agent(), name=AGENT_NAME)
        self._runner.start()
        log.info("durable runtime started: workflow=%s model=%s", self._runner.workflow_name, llm.describe())

    def shutdown(self) -> None:
        if self._runner:
            self._runner.shutdown()

    async def ask(self, prompt: str, session_id: str, traceparent: str | None = None) -> str:
        """Run one turn as a workflow and return the answer text."""
        if self._runner is None:
            raise RuntimeError("Runner not started")
        r = self._runner
        client = r._workflow_client
        assert client is not None
        skey = trace.session_key(session_id)
        traceparent = trace.valid(traceparent)
        recovery.note_request(skey, traceparent)

        # A question from this conversation was interrupted by a crash and is
        # waiting for a live flow: this request provides it. Return that answer.
        orphan = recovery.waiting_workflow(skey)
        if orphan:
            log.info("turn attach workflow=%s (recovering an interrupted question)", orphan)
            question, answer = await self._result(orphan, with_question=True)
            self._remember(session_id, question or prompt, answer)
            return (
                "↻ Recovered after a restart. Your earlier question"
                + (f" (“{question}”)" if question else "")
                + " was finished from its last checkpoint:\n\n"
                + answer
            )

        history = self._histories.get(session_id, [])
        messages = [*history, Message(role=MessageRole.USER, content=prompt)]
        wf_input = AgentWorkflowInput(
            agent_config=r._get_agent_config(),
            task_config=TaskConfig(description=prompt, expected_output=EXPECTED_OUTPUT),
            messages=messages,
            session_id=session_id,
            iteration=0,
            max_iterations=r._max_iterations,
        )
        instance_id = trace.workflow_id(session_id, traceparent)
        if CRASH_DEMO and "#crash" in prompt:
            _started_here.add(instance_id)
        log.info("turn start workflow=%s traceparent=%s", instance_id, "yes" if traceparent else "MISSING")
        await asyncio.to_thread(
            client.schedule_new_workflow,
            workflow=crewai_workflow.agent_workflow,
            input=wf_input.to_dict(),
            instance_id=instance_id,
        )
        _, answer = await self._result(instance_id)
        self._remember(session_id, prompt, answer)
        return answer

    async def _result(self, instance_id: str, with_question: bool = False) -> tuple[str | None, str]:
        """Wait for a workflow to finish; return (its question, its answer)."""
        client = self._runner._workflow_client  # type: ignore[union-attr]
        state = await asyncio.to_thread(
            client.wait_for_workflow_completion, instance_id, timeout_in_seconds=TURN_TIMEOUT_SECONDS
        )
        if state is None:
            raise TimeoutError(f"workflow {instance_id} did not finish in {TURN_TIMEOUT_SECONDS}s")
        status = state.runtime_status.name
        if status != "COMPLETED":
            detail = state.failure_details.message if state.failure_details else status
            raise RuntimeError(f"workflow {instance_id} {status}: {detail}")
        out = AgentWorkflowOutput.from_dict(_json_loads(state.serialized_output))
        if out.status != "completed" or not out.final_response:
            raise RuntimeError(out.error or f"agent finished with status {out.status}")
        log.info("turn done workflow=%s iterations=%s", instance_id, out.iterations)
        question = None
        if with_question:
            try:
                question = _json_loads(state.serialized_input)["task_config"]["description"]
            except (KeyError, TypeError, ValueError):
                pass
        return question, out.final_response

    def _remember(self, session_id: str, prompt: str, answer: str) -> None:
        self._histories[session_id] = [
            *self._histories.get(session_id, []),
            Message(role=MessageRole.USER, content=prompt),
            Message(role=MessageRole.ASSISTANT, content=answer),
        ][-HISTORY_TURNS * 2 :]


def _json_loads(s: str | None) -> dict[str, Any]:
    import json

    v = json.loads(s or "{}")
    return json.loads(v) if isinstance(v, str) else v
