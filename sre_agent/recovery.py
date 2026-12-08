"""Finish a question after a crash, under a live Nasiko flow ("say continue").

Diagrid resumes an interrupted workflow on the restarted process. But Nasiko's
LLM router only serves calls for a flow that is still live, and a flow ends
when its A2A request ends: the crash dropped the original request, so the
resumed LLM call gets 403 "traceparent does not resolve to a live flow".

Any new message in the SAME conversation opens a new live flow for the same
user and session. So:

  - the resumed LLM activity, refused for a dead flow, waits (up to
    RECOVERY_WAIT_SECONDS) for a newer traceparent from its session, then
    retries with it (`wait_for_live_traceparent`);
  - the server records every incoming request's traceparent per session
    (`note_request`), and if a question from that session is waiting, it
    attaches the new request to that workflow and returns the recovered answer
    instead of starting a new question (`waiting_workflow`).

Billing stays strict: same user, same session, a live flow the agent is part of.
State is in process memory, which is enough because the resumed activity and the
user's next message land on the same (restarted) process. With several replicas,
keep it in a Diagrid state store instead.
"""

import os
import threading

RECOVERY_WAIT_SECONDS = float(os.environ.get("RECOVERY_WAIT_SECONDS", "900"))
DEAD_FLOW = "does not resolve to a live flow"

_cond = threading.Condition()
_latest: dict[str, str] = {}  # session key -> newest traceparent seen
_waiting: dict[str, str] = {}  # session key -> workflow id waiting for a live flow


def _trace_id(tp: str | None) -> str:
    return (tp or "").split("-")[1] if tp and tp.count("-") >= 3 else ""


def note_request(session: str, traceparent: str | None) -> None:
    """Record a request's traceparent; wakes any workflow of this session that waits."""
    if not traceparent:
        return
    with _cond:
        _latest[session] = traceparent
        _cond.notify_all()


def waiting_workflow(session: str) -> str | None:
    """The workflow of this session that is waiting for a live flow, if any."""
    with _cond:
        return _waiting.get(session)


def wait_for_live_traceparent(session: str, instance_id: str, dead: str | None) -> str | None:
    """Block until this session has a traceparent with a different trace id than `dead`."""

    def newer() -> bool:
        return bool(_latest.get(session)) and _trace_id(_latest[session]) != _trace_id(dead)

    with _cond:
        _waiting[session] = instance_id
        try:
            ok = _cond.wait_for(newer, timeout=RECOVERY_WAIT_SECONDS)
            return _latest[session] if ok else None
        finally:
            if _waiting.get(session) == instance_id:
                del _waiting[session]
