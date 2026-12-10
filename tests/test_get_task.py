import pytest
from a2a.helpers.proto_helpers import new_task_from_user_message, new_text_part
from a2a.server.agent_execution import AgentExecutor
from a2a.server.context import ServerCallContext
from a2a.types import GetTaskRequest, Message, Part, Role, SendMessageRequest, TaskState

from sre_agent.get_task import WORKFLOW_KEY, SreRequestHandler, workflow_of
from sre_agent.nasiko_state import make_task_store
from sre_agent.server import GraphAgentExecutor, load_card

from .conftest import workflow_state

CALL = ServerCallContext()
INSTANCE = "sre-ctx1-1234abcd"


class IdleExecutor(AgentExecutor):
    async def execute(self, context, event_queue):  # pragma: no cover - not called
        raise AssertionError

    async def cancel(self, context, event_queue):  # pragma: no cover
        raise AssertionError


def handler_for(agent, executor=None):
    return SreRequestHandler(
        agent_executor=executor or IdleExecutor(), task_store=make_task_store(), agent_card=load_card(),
        agent=agent, durable=True,
    )


async def working_task(handler, history: int = 3):
    """A task as the live turn leaves it mid-question: working, workflow recorded, some history."""
    msg = Message(role=Role.ROLE_USER, message_id="m0", context_id="ctx1", parts=[Part(text="Who is on call?")])
    task = new_task_from_user_message(msg)
    for i in range(1, history):
        task.history.append(Message(role=Role.ROLE_AGENT, message_id=f"m{i}", parts=[new_text_part(f"note {i}")]))
    task.status.state = TaskState.TASK_STATE_WORKING
    task.status.message.CopyFrom(Message(role=Role.ROLE_AGENT, message_id="s", parts=[new_text_part("Searching…")]))
    task.metadata.update({WORKFLOW_KEY: INSTANCE})
    await handler.task_store.save(task, CALL)
    return task


async def test_completed_workflow_completes_the_task_and_saves_it(agent, workflows):
    handler = handler_for(agent)
    task = await working_task(handler)
    workflows.states[INSTANCE] = workflow_state("COMPLETED", answer="Ivan is on call.")

    got = await handler.on_get_task(GetTaskRequest(id=task.id), CALL)

    assert got.status.state == TaskState.TASK_STATE_COMPLETED
    assert [a.name for a in got.artifacts] == ["answer"]
    assert got.artifacts[0].parts[0].text == "Ivan is on call."
    saved = await handler.task_store.get(task.id, CALL)
    assert saved.status.state == TaskState.TASK_STATE_COMPLETED
    # Later questions in the conversation see the recovered turn.
    assert [m.content for m in agent._histories["ctx1"]] == ["Who is on call?", "Ivan is on call."]


async def test_running_workflow_leaves_the_task_working(agent, workflows):
    handler = handler_for(agent)
    task = await working_task(handler)
    workflows.states[INSTANCE] = workflow_state("RUNNING")

    got = await handler.on_get_task(GetTaskRequest(id=task.id), CALL)

    assert got.status.state == TaskState.TASK_STATE_WORKING
    assert (await handler.task_store.get(task.id, CALL)).status.state == TaskState.TASK_STATE_WORKING


async def test_turn_still_live_in_this_process_is_left_alone(agent, workflows):
    handler = handler_for(agent)
    task = await working_task(handler)
    agent._live.add(INSTANCE)

    got = await handler.on_get_task(GetTaskRequest(id=task.id), CALL)

    assert got.status.state == TaskState.TASK_STATE_WORKING


@pytest.mark.parametrize("state", ["FAILED", None])
async def test_failed_or_missing_workflow_fails_the_task(agent, workflows, state):
    handler = handler_for(agent)
    task = await working_task(handler)
    if state:
        workflows.states[INSTANCE] = workflow_state(state)

    got = await handler.on_get_task(GetTaskRequest(id=task.id), CALL)

    assert got.status.state == TaskState.TASK_STATE_FAILED
    assert got.status.message.parts[0].text.startswith("Agent error:")


async def test_history_length_trims_the_reply_but_the_full_history_is_saved(agent, workflows):
    handler = handler_for(agent)
    task = await working_task(handler, history=3)
    workflows.states[INSTANCE] = workflow_state("COMPLETED", answer="done")

    got = await handler.on_get_task(GetTaskRequest(id=task.id, history_length=1), CALL)

    assert len(got.history) == 1
    saved = await handler.task_store.get(task.id, CALL)
    # 3 messages + the working status message moved to history, as the SDK does.
    assert len(saved.history) == 4
    assert saved.history[-1].parts[0].text == "Searching…"


class FakeAgent:
    """What the executor needs from DurableAgent, without Diagrid."""

    def __init__(self) -> None:
        self.asked: list[tuple] = []

    @staticmethod
    def new_instance_id(session_id, traceparent):
        return f"sre-{session_id}-cafebabe"

    async def ask(self, prompt, session_id, traceparent=None, instance_id=None, context=None):
        self.asked.append((prompt, session_id, instance_id, context))
        return "the answer"


async def test_workflow_instance_id_round_trips_through_the_in_memory_task_store():
    fake = FakeAgent()
    handler = handler_for(fake, executor=GraphAgentExecutor(fake, startup_error=None))
    msg = Message(
        role=Role.ROLE_USER, message_id="u1", context_id="ctx9",
        parts=[Part(text="Who owns checkout-api?"), Part(text="Current date and time: 2026-12-09")],
    )

    result = await handler.on_message_send(SendMessageRequest(message=msg), CALL)

    stored = await handler.task_store.get(result.id, CALL)
    assert workflow_of(stored) == "sre-ctx9-cafebabe"
    assert fake.asked == [("Who owns checkout-api?", "ctx9", "sre-ctx9-cafebabe", "Current date and time: 2026-12-09")]
    assert stored.status.state == TaskState.TASK_STATE_COMPLETED


def test_workflow_of_is_none_without_metadata():
    task = new_task_from_user_message(Message(role=Role.ROLE_USER, message_id="m", parts=[Part(text="q")]))

    assert workflow_of(task) is None
