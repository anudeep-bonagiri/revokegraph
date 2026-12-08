"""Carry the A2A request's W3C trace context onto the agent's LLM calls.

Nasiko's LLM router rejects (403) any agent LLM call that doesn't carry the
`traceparent` of the inbound A2A request: that's how it attributes tokens and
cost to a user and session. In durable mode the LLM call runs inside a Dapr
activity, on a worker thread, possibly after a restart, so the request's
context is long gone by then.

So we put the trace id and parent span id INTO the workflow instance id when
the turn starts (`workflow_id`), and the LLM activity reads them back out of
its own instance id (`activity_scope`). Nothing lives only in memory, so an
activity that resumes after a container restart still sends the header.
"""

from __future__ import annotations

import contextvars
import re
import uuid
from contextlib import contextmanager
from typing import Iterator

_TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
_IN_ID = re.compile(r"-t([0-9a-f]{32})s([0-9a-f]{16})f([0-9a-f]{2})-")

_current: contextvars.ContextVar[str | None] = contextvars.ContextVar("traceparent", default=None)


def session_key(session_id: str) -> str:
    """The session id as it appears inside workflow instance ids."""
    return re.sub(r"[^A-Za-z0-9_.]", "_", session_id)[:64]


def workflow_id(session_id: str, traceparent: str | None) -> str:
    """A fresh workflow instance id for one turn, carrying the traceparent if any."""
    m = _TRACEPARENT.match((traceparent or "").strip().lower())
    tp = f"-t{m[1]}s{m[2]}f{m[3]}" if m else ""
    return f"sre-{session_key(session_id)}{tp}-{uuid.uuid4().hex[:8]}"


def session_from_workflow_id(instance_id: str) -> str | None:
    """Inverse of workflow_id() for the session part."""
    m = re.match(r"^sre-([A-Za-z0-9_.]+?)(?:-t[0-9a-f]{32}s[0-9a-f]{16}f[0-9a-f]{2})?-[0-9a-f]{8}$", instance_id or "")
    return m[1] if m else None


def valid(traceparent: str | None) -> str | None:
    tp = (traceparent or "").strip().lower()
    return tp if _TRACEPARENT.match(tp) else None


def traceparent_from_workflow_id(instance_id: str) -> str | None:
    m = _IN_ID.search(instance_id or "")
    return f"00-{m[1]}-{m[2]}-{m[3]}" if m else None


@contextmanager
def activity_scope(traceparent: str | None) -> Iterator[None]:
    """Make the LLM calls in this block carry `traceparent`."""
    token = _current.set(traceparent)
    try:
        yield
    finally:
        _current.reset(token)


def outbound_headers() -> dict[str, str]:
    tp = _current.get()
    return {"traceparent": tp} if tp else {}
