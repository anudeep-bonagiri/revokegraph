"""Tests run without Diagrid, Nasiko or a model: Dapr is faked, the task store is in memory."""

import json
import os
from enum import Enum
from pathlib import Path
from types import SimpleNamespace

import pytest

# Repo root, so load_card() finds AgentCard.json; no platform store, no telemetry export.
os.chdir(Path(__file__).resolve().parent.parent)
for key in ("NASIKO_STATE_URL", "NASIKO_AGENT_TOKEN", "OTEL_EXPORTER_OTLP_ENDPOINT"):
    os.environ.pop(key, None)
os.environ.setdefault("OPENAI_API_KEY", "test")


class Status(Enum):
    RUNNING = 1
    COMPLETED = 2
    FAILED = 3


def workflow_state(status: str, answer: str | None = None, question: str = "Who is on call?"):
    """A stand-in for dapr.ext.workflow.WorkflowState."""
    output = {"final_response": answer, "messages": [], "iterations": 2, "status": "completed"}
    return SimpleNamespace(
        runtime_status=Status[status],
        serialized_output=json.dumps(output) if status == "COMPLETED" else None,
        serialized_input=json.dumps({"task_config": {"description": question}}),
        failure_details=SimpleNamespace(message="boom") if status == "FAILED" else None,
    )


class FakeWorkflowClient:
    def __init__(self) -> None:
        self.states: dict[str, object] = {}

    def get_workflow_state(self, instance_id: str, *, fetch_payloads: bool = True):
        return self.states.get(instance_id)


@pytest.fixture
def workflows() -> FakeWorkflowClient:
    return FakeWorkflowClient()


@pytest.fixture
def agent(workflows):
    """A real DurableAgent whose Diagrid runner is a fake that only has a workflow client."""
    from sre_agent.durable import DurableAgent

    a = DurableAgent()
    a._runner = SimpleNamespace(_workflow_client=workflows)
    return a
