"""GetTask that finishes a task whose turn was cut by a restart.

When the process dies mid-question, the A2A task stays `working` in the task
store and Diagrid resumes the turn's workflow on the restarted process. Nasiko
(a release with durable-agent stream recovery) then polls A2A `GetTask` for the
task. This handler answers it from the workflow:

  - still running        -> the task as stored (`working`): the platform asks again
  - completed            -> the task completed with the answer, saved, as the
                            live turn would have left it
  - failed, or not found -> the task failed with a short reason

Task -> workflow: the executor writes the turn's workflow instance id into the
task's metadata (WORKFLOW_KEY) when it marks the task `working`, before the
workflow is scheduled. That save is a status change, so the durable task store
writes it before returning, and the mapping lives exactly as long as the task.
"""

from __future__ import annotations

import uuid

from a2a.helpers.proto_helpers import new_text_part
from a2a.server.context import ServerCallContext
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.types import Artifact, GetTaskRequest, Message, Role, Task, TaskState
from a2a.utils.task import apply_history_length

from .durable import Collected, DurableAgent

WORKFLOW_KEY = "workflow_instance_id"
UNFINISHED = (TaskState.TASK_STATE_SUBMITTED, TaskState.TASK_STATE_WORKING)


def workflow_of(task: Task) -> str | None:
    """The workflow instance id the executor recorded on the task, if any."""
    if WORKFLOW_KEY not in task.metadata:
        return None
    return str(task.metadata[WORKFLOW_KEY]) or None


def finished_task(task: Task, outcome: Collected) -> Task:
    """A copy of `task` as the live turn leaves it: on success the answer as the
    `answer` artifact and status completed; otherwise status failed with the
    reason as the status message. The working status message moves to history,
    as the SDK's task manager does on a status update."""
    done = Task()
    done.CopyFrom(task)
    if done.status.HasField("message"):
        done.history.append(done.status.message)
    done.status.Clear()
    if outcome.ok:
        answer = Artifact(artifact_id=uuid.uuid4().hex, name="answer", parts=[new_text_part(outcome.text)])
        done.artifacts.append(answer)
        done.status.state = TaskState.TASK_STATE_COMPLETED
    else:
        done.status.state = TaskState.TASK_STATE_FAILED
        done.status.message.CopyFrom(
            Message(
                role=Role.ROLE_AGENT, task_id=task.id, context_id=task.context_id,
                message_id=uuid.uuid4().hex, parts=[new_text_part(outcome.text)],
            )
        )
    done.status.timestamp.GetCurrentTime()
    return done


class SreRequestHandler(DefaultRequestHandler):
    def __init__(self, *args, agent: DurableAgent, durable: bool, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._agent = agent
        self._durable = durable  # False when the Diagrid runtime didn't start

    async def on_get_task(self, params: GetTaskRequest, context: ServerCallContext) -> Task | None:
        task = await super().on_get_task(params, context)
        if task is None or task.status.state not in UNFINISHED or not self._durable:
            return task
        instance_id = workflow_of(task)
        if not instance_id:
            return task
        outcome = await self._agent.collect(instance_id, task.context_id)
        if outcome is None:
            return task
        # `task` may be trimmed to the request's history_length: save the full one.
        full = await self.task_store.get(params.id, context) or task
        done = finished_task(full, outcome)
        await self.task_store.save(done, context)
        return apply_history_length(done, params)
