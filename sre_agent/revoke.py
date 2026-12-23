"""RevokeGraph: contain a compromised account and rotate the shared keys it could read.

One incident is ONE durable workflow on Diagrid, in three phases:

  1. Contain   plain code, no approval, no model. Revoke the person's own
               credentials and mark every shared key they could read as compromised.
  2. Triage    the CrewAI agent (a durable child workflow) reads the exposure
               map from the graph and decides which key to rotate first. Then
               the workflow waits for the manager's approval. The wait is
               durable: kill the agent while it waits and it comes back waiting.
  3. Rotate    plain code, no model. Per key: create ONE replacement, move the
               services one at a time (retrying a transient 503 with backoff),
               health-check each, and retire the old key only when every
               service is healthy. A failed check stops that key there.

Every write to the key service carries the idempotency key
`<workflow instance id>:<step>:<target>`. Diagrid runs an activity again when
the process died before its result was recorded; the key makes that second
request a no-op, so a kill at any point cannot create a second key or retire a
key early.

The model's judgment sits BEFORE the risky steps. After approval nothing needs
a model call, so a killed run finishes without anyone typing anything.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import timedelta
from typing import Any

from dapr.ext.workflow import DaprWorkflowContext, RetryPolicy, WorkflowActivityContext, when_any
from diagrid.agent.crewai import AgentWorkflowInput, Message, MessageRole, TaskConfig

from . import access, memory, recovery, trace, world

log = logging.getLogger("sre_agent.revoke")

WORKFLOW_NAME = "revokegraph.incident"
APPROVAL_MINUTES = int(os.environ.get("APPROVAL_MINUTES", "45"))
TURN_TIMEOUT_SECONDS = int(os.environ.get("INVOKE_TIMEOUT_SECONDS", "300"))
SLOW_SECONDS = int(os.environ.get("SLOW_SECONDS", "8"))
TRIAGE = os.environ.get("REVOKE_TRIAGE", "on").lower() not in ("off", "0", "false", "no")
CRASH_DEMO = os.environ.get("CRASH_DEMO", "").lower() in ("1", "true", "yes")
CRASH_AFTER_PUSHES = int(os.environ.get("CRASH_AFTER_PUSHES", "3"))
TRIAGE_TIMEOUT_SECONDS = int(os.environ.get("TRIAGE_TIMEOUT_SECONDS", "90"))

RETRY = RetryPolicy(
    first_retry_interval=timedelta(seconds=2),
    max_number_of_attempts=6,
    backoff_coefficient=2.0,
    max_retry_interval=timedelta(seconds=15),
)

TRIAGE_PROMPT = """SECURITY ALERT: the account of {name} ({pid}) is confirmed compromised.
Their personal access has already been revoked. Call exposure_map with "{pid}" to see every
shared production key they could read, which services use each key, and what each key unlocks.

Decide which key to rotate FIRST. Weigh the damage if the key is abused right now against the
outage risk of rotating it (tier 1 services, how many other services depend on them).

Answer in under 120 words: one sentence per key on its risk, then the order and why.
End with exactly one line in this form:
ORDER: <key id>, <key id>"""
TRIAGE_EXPECTED = "A short risk note per key, the rotation order with the reason, and a final ORDER: line."

_begun_here: set[str] = set()  # incidents this process started or approved
_resumed: set[str] = set()
_crash_armed: dict[str, list] = {}  # incident -> [step, how many of that step until this process kills itself]


# ---------------------------------------------------------------- activities
def _note_resumed(instance_id: str, step: str) -> None:
    if instance_id in _begun_here or instance_id in _resumed:
        return
    _resumed.add(instance_id)
    log.warning(
        "RECOVERY: resuming incident=%s at step [%s]; it was started by a process that is gone "
        "(crash, kill or restart). Steps that finished before are not redone.",
        instance_id, step,
    )


def map_exposure(ctx: WorkflowActivityContext, inp: dict) -> dict:
    """Graph: what the person could reach. Key service: which version of each key is in use."""
    _note_resumed(ctx.workflow_id, "map exposure")
    exp = access.exposure(inp["person_id"])
    doc = world.snapshot()
    for k in exp["keys"]:
        versions = doc["keys"][k["id"]]["versions"]
        in_use = [v for v, m in versions.items() if m["status"] in ("ACTIVE", "COMPROMISED")]
        k["version"] = in_use[-1] if in_use else None
    exp["keys"] = [k for k in exp["keys"] if k["version"]]
    return exp


def key_service(ctx: WorkflowActivityContext, inp: dict) -> dict:
    """One write to the key service. A 503 raises, and the workflow's retry policy backs off."""
    run = inp["run"]
    _note_resumed(ctx.workflow_id, f"{inp['op']} {inp['target']}")
    try:
        out = world.act(inp["op"], inp["target"], inp["idem"], run, **(inp.get("args") or {}))
    except world.Refused as e:
        log.warning("key service refused %s %s: %s", inp["op"], inp["target"], e)
        return {"refused": str(e)}
    log.info(
        "key service %s %s -> %s", inp["op"], inp["target"],
        "answered from its record (no change)" if out.get("replayed") else "applied",
    )
    _remember()
    armed = _crash_armed.get(run)
    if armed and inp["op"] == armed[0] and not out.get("replayed"):
        armed[1] -= 1
        if armed[1] <= 0:
            # The key service has applied this write; this process dies before telling
            # Diagrid. Like an OOM kill between a side effect and its checkpoint.
            log.warning("CRASH_DEMO: killing the process right after [%s %s] was applied (incident=%s)", inp["op"], inp["target"], run)
            logging.shutdown()
            os._exit(1)
    return out


def _remember() -> None:
    """Bring the graph's incident memory up to date with the key service's record."""
    try:
        memory.sync()
    except Exception as e:  # the graph is a view of the record; a failed view must not stop the rotation
        log.warning("incident memory graph not updated: %s", e)


def final_report(ctx: WorkflowActivityContext, inp: dict) -> str:
    _note_resumed(ctx.workflow_id, "final report")
    doc = world.snapshot()
    run = inp["run"]
    outcome = inp.get("outcome", "converged")
    if outcome == "converged" and not all(ok for ok, _ in world.checks(doc, inp["person"]["id"], inp["key_ids"])):
        outcome = "incomplete"  # a service failed its check, so its old key was left in place
    text = report(doc, run, inp["person"], inp["key_ids"], outcome, inp.get("approved_by"))
    inc = doc.get("incident") or {}
    if inc.get("run") == run:
        world.set_incident({**inc, "status": outcome})
    return text


# ---------------------------------------------------------------- the workflow
def _call(ctx: DaprWorkflowContext, run: str, op: str, target: str, step: str, **args: Any):
    return ctx.call_activity(
        "key_service",
        input={"op": op, "target": target, "idem": f"{run}:{step}", "run": run, "args": args},
        retry_policy=RETRY,
    )


def plan_order(keys: list[dict], triage_text: str) -> list[str]:
    """The model's ORDER: line if it names real keys, else the graph's default order."""
    ids = [k["id"] for k in keys]
    m = re.search(r"ORDER:\s*(.+)", triage_text or "")
    picked = [t.strip(" `.*") for t in m[1].split(",")] if m else []
    ordered = [i for i in picked if i in ids]
    return ordered + [i for i in ids if i not in ordered]


def incident_workflow(ctx: DaprWorkflowContext, inp: dict):
    run = ctx.instance_id
    person = inp["person"]

    def status(phase: str, **extra: Any) -> None:
        ctx.set_custom_status(json.dumps({"phase": phase, **extra}))

    # ---- Phase 1: contain. No approval, no model.
    status("1 contain")
    exp = yield ctx.call_activity("map_exposure", input={"person_id": person["id"]}, retry_policy=RETRY)
    for c in exp["personal"]:
        yield _call(ctx, run, "revoke_credential", c["id"], f"revoke:{c['id']}")
    for k in exp["keys"]:
        yield _call(ctx, run, "flag_compromised", k["id"], f"flag:{k['id']}",
                    version=k["version"], why=f"readable by {person['name']}")
    key_ids = [k["id"] for k in exp["keys"]]
    done = {"run": run, "person": person, "key_ids": key_ids}

    def finish(text: str, steps: int) -> dict:
        # Same shape as the agent workflow's output, so GetTask can hand it back after a restart.
        return {"final_response": text, "messages": [], "iterations": steps, "status": "completed", "error": None}

    if not exp["keys"]:
        text = yield ctx.call_activity("final_report", input={**done, "outcome": "converged"})
        return finish(text, 1)

    # ---- Phase 2: triage by the CrewAI agent (durable child workflow), then approval.
    status("2 triage")
    triage = ""
    if inp.get("triage_input"):
        # The model is advisory. If it fails, or takes longer than the timer (for example its
        # pod was killed mid-call), carry on with the graph's order instead of blocking.
        child = ctx.call_child_workflow(inp["agent_workflow"], input=inp["triage_input"], instance_id=inp["triage_id"])
        timer = ctx.create_timer(timedelta(seconds=TRIAGE_TIMEOUT_SECONDS))
        try:
            first = yield when_any([child, timer])
            if first == child:
                triage = (child.get_result() or {}).get("final_response") or ""
            elif not ctx.is_replaying:
                log.warning("triage agent did not answer in %ss; using the graph's default order", TRIAGE_TIMEOUT_SECONDS)
        except Exception as e:
            triage = ""
            if not ctx.is_replaying:
                log.warning("triage agent failed (%s); using the graph's default order", type(e).__name__)
    order = plan_order(exp["keys"], triage)
    keys = sorted(exp["keys"], key=lambda k: order.index(k["id"]))
    status("2 awaiting approval", exposure=exp, order=order, triage=triage)
    try:
        approval = yield ctx.wait_for_external_event("approval", timeout=timedelta(minutes=APPROVAL_MINUTES))
    except Exception:
        approval = None
    approval = approval if isinstance(approval, dict) else {"approved": False, "by": "nobody (approval window expired)"}
    yield _call(ctx, run, "record_approval", "rotation of " + ", ".join(k["name"] for k in keys), "approval",
                approved=bool(approval.get("approved")), by=approval.get("by"))
    if not approval.get("approved"):
        status("done")
        text = yield ctx.call_activity("final_report", input={**done, "outcome": "denied", "approved_by": approval.get("by")})
        return finish(text, 2)

    # ---- Phase 3: rotate. Plain code, no model. Safe to kill anywhere.
    pace = int(approval.get("pace") or 0)
    steps = 0
    for k in keys:
        status("3 rotate", key=k["name"], step="create replacement")
        minted = yield _call(ctx, run, "mint", k["id"], f"mint:{k['id']}")
        new = minted["version"]
        healthy = True
        for s in k["services"]:
            if pace:
                yield ctx.create_timer(timedelta(seconds=pace))
            status("3 rotate", key=k["name"], step=f"move {s['name']} to {new}")
            yield _call(ctx, run, "push", s["id"], f"push:{k['id']}:{s['id']}", key=k["id"], version=new)
            check = yield _call(ctx, run, "verify", s["id"], f"verify:{k['id']}:{s['id']}", key=k["id"], version=new)
            healthy = healthy and bool(check.get("ok"))
            steps += 2
            if not healthy:
                break  # leave the other services on the key that works, and the old key in place
        if healthy:
            status("3 rotate", key=k["name"], step=f"retire {k['version']}")
            yield _call(ctx, run, "retire", k["id"], f"retire:{k['id']}", version=k["version"])
    status("done")
    text = yield ctx.call_activity("final_report", input={**done, "outcome": "converged", "approved_by": approval.get("by")})
    return finish(text, steps)


def register(rt: Any) -> None:
    rt.register_workflow(incident_workflow, name=WORKFLOW_NAME)
    rt.register_activity(map_exposure, name="map_exposure")
    rt.register_activity(key_service, name="key_service")
    rt.register_activity(final_report, name="final_report")


# ---------------------------------------------------------------- text
def _mark(ok: bool) -> str:
    return "✅" if ok else "❌"


def report(doc: dict, run: str, person: dict, key_ids: list[str], outcome: str, approved_by: str | None) -> str:
    checks = world.checks(doc, person["id"], key_ids)
    rows = world.request_summary(doc, run)
    replayed = sum(g["replayed"] for g in rows)
    retried = sum(1 for g in rows for e in g["errors"] if e == "503")
    double = [g for g in rows if g["applied"] > 1]
    head = {
        "converged": f"## {person['name']}: contained, shared keys rotated",
        "incomplete": f"## {person['name']}: contained, rotation NOT finished. See the failed checks below",
        "denied": f"## {person['name']}: contained, rotation NOT approved",
    }.get(outcome, f"## {person['name']}: {outcome}")
    lines = [head, "", "**End state, read back from the key service (simulated)**"]
    lines += [f"- {_mark(ok)} {text}" for ok, text in checks]
    if approved_by:
        lines += ["", f"Decision on the shared keys: {'approved' if outcome != 'denied' else 'denied'} by {approved_by}."]
    lines += ["", "**Every request this run sent to the key service**", world.requests_table(doc, run), ""]
    lines.append(
        f"Applied more than once: {len(double)}. Re-sent after a restart and answered from the key service's "
        f"record: {replayed}. Transient 503s retried with backoff: {retried}."
    )
    lines += ["", memory.graph_section(doc, person["id"], run)]
    lines += ["", world.state_table(doc), "", f"Run (same id before and after any restart): `{run}`"]
    return "\n".join(lines)


def plan_message(cs: dict, person: dict) -> str:
    exp = cs["exposure"]
    order = cs.get("order") or [k["id"] for k in exp["keys"]]
    by_id = {k["id"]: k for k in exp["keys"]}
    lines = [
        f"**Contained.** {person['name']}'s own access is revoked ({len(exp['personal'])} of {len(exp['personal'])}): "
        + ", ".join(c["kind"].replace("_", " ") for c in exp["personal"]) + ".",
        "",
        f"**Still exposed: {len(exp['keys'])} shared production keys {person['name'].split()[0]} could read** (from the graph)",
        "",
        "| Key | Reached through | Unlocks | Services using it (tier, on call) |",
        "|---|---|---|---|",
    ]
    for kid in order:
        k = by_id[kid]
        via = " → ".join(dict.fromkeys([*k["roles"], *k["via"]]))
        unlocks = ", ".join(f"{a['name']} ({a['sensitivity']})" for a in k["unlocks"])
        svcs = "; ".join(f"{s['name']} (tier {s['tier']}, {s['on_call'] or 'nobody on call'})" for s in k["services"])
        lines.append(f"| {k['name']} `{k['id']}` {k['version']} | {via} | {unlocks} | {svcs} |")
    if cs.get("triage"):
        lines += ["", "**Triage (the model's one call):**", "", cs["triage"].strip()]
    else:
        lines += ["", "_The triage model did not answer in time, so this uses the graph's default order: the key that unlocks the most sensitive data first._"]
    mgr = (exp.get("manager") or {}).get("name") or "the security lead"
    lines += [
        "",
        "**Plan:** rotate " + ", then ".join(by_id[i]["name"] for i in order) + ". For each key: create one replacement, "
        "move its services one at a time (lowest tier first), health-check each, and retire the old key only when all are healthy.",
        "",
        f"Rotating touches production, so {mgr} ({person['name'].split()[0]}'s manager) has to approve. "
        "Reply `approve` to rotate, or `deny`. (`approve slow` paces the steps so you can kill the pod mid-rotation.)",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- chat commands
_LABEL = re.compile(r"^(?:user|human|you|current message|latest message|message|question|input)\s*[:\-]\s*", re.I)


def parse_message(texts: list[str]) -> tuple[str, str] | None:
    """The command in a chat message. A platform may send earlier turns or notes along with
    the new text, so every line of every text part is checked and the LAST command wins."""
    hit = None
    for t in texts:
        for line in t.splitlines():
            s = line.strip()
            if not s or s[0] in "|*-#>`_":  # tables and markup are replies, not commands
                continue
            cmd = parse(_LABEL.sub("", s))
            if cmd:
                hit = cmd
    return hit


def parse(prompt: str) -> tuple[str, str] | None:
    """Which RevokeGraph command one line is, if any."""
    low = prompt.strip().lower()
    if len(low) > 240:
        return None
    first = low.split()[0].strip(":,.!") if low else ""
    if first in ("approve", "approved"):
        return "approve", low
    if first in ("deny", "denied", "reject"):
        return "deny", low
    if first in ("status", "state", "continue"):
        return "status", low
    if first == "reset":
        return "reset", low
    if first == "alert" or (not low.endswith("?") and any(w in low for w in ("phish", "compromised", "breach"))):
        return "alert", prompt
    return None


WORKING = {
    "alert": "Containing the account and mapping what it could reach…",
    "approve": "Rotating the shared keys…",
    "deny": "Recording the decision…",
    "status": "Reading the incident…",
    "reset": "Resetting the simulated key service…",
}


def _loads(s: str | None) -> Any:
    v = json.loads(s or "null")
    return json.loads(v) if isinstance(v, str) else v


def _client(agent: Any) -> Any:
    if agent._runner is None:
        raise RuntimeError("Runner not started")
    return agent._runner._workflow_client


async def open_run() -> str | None:
    """The workflow id of the incident in progress, if there is one."""
    inc = (await asyncio.to_thread(world.snapshot)).get("incident")
    return inc["run"] if inc else None


async def _state(agent: Any, run: str) -> tuple[str, dict, Any]:
    st = await asyncio.to_thread(_client(agent).get_workflow_state, run, fetch_payloads=True)
    if st is None:
        return "NOT_FOUND", {}, None
    return st.runtime_status.name, (_loads(getattr(st, "serialized_custom_status", None)) or {}), st


def _final(st: Any) -> str:
    if st.runtime_status.name != "COMPLETED":
        detail = st.failure_details.message if st.failure_details else st.runtime_status.name
        return f"The incident workflow ended as {st.runtime_status.name}: {detail}"
    return (_loads(st.serialized_output) or {}).get("final_response") or "(no report)"


async def _wait(agent: Any, run: str, until_phase: str | None) -> tuple[str, dict, Any]:
    """Poll until the workflow ends or reaches `until_phase`."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + TURN_TIMEOUT_SECONDS
    while True:
        status, cs, st = await _state(agent, run)
        if status in ("COMPLETED", "FAILED", "TERMINATED") or (until_phase and cs.get("phase") == until_phase):
            return status, cs, st
        if loop.time() > deadline:
            raise TimeoutError(f"incident {run} is still at phase [{cs.get('phase')}] after {TURN_TIMEOUT_SECONDS}s")
        await asyncio.sleep(1.0)


async def handle(agent: Any, cmd: tuple[str, str], session_id: str, traceparent: str | None, instance_id: str) -> str:
    kind, text = cmd
    # A triage step cut by a restart waits for a live request in its conversation: this is one.
    recovery.note_request(trace.session_key(session_id), trace.valid(traceparent))
    doc = await asyncio.to_thread(world.snapshot)
    inc = doc.get("incident")

    if kind == "reset":
        if inc:
            try:
                await asyncio.to_thread(_client(agent).terminate_workflow, inc["run"])
            except Exception:
                pass
        await asyncio.to_thread(world.reset)
        await asyncio.to_thread(memory.reset)
        return "The simulated key service is back to its starting state.\n\n" + world.state_table(await asyncio.to_thread(world.snapshot))

    if kind == "alert":
        if inc and inc.get("status") == "running":
            status, cs, st = await _state(agent, inc["run"])
            if status in ("RUNNING", "PENDING"):
                return "An incident is already open.\n\n" + await _status_text(agent, inc)
            unfinished = status in ("FAILED", "TERMINATED")
        else:
            unfinished = bool(inc) and inc.get("status") == "incomplete"
        if unfinished:
            # A new run would create another replacement key and lose track of the last one.
            return (
                f"The last rotation did not finish (run `{inc['run']}`), so a replacement key may still be live. "
                "Finish or undo it by hand before opening a new incident. In this simulation, `reset` does that.\n\n"
                + world.state_table(doc)
            )
        person = access.find_person(text)
        if not person:
            return "I couldn't match that alert to a person in the graph. Name them, for example: `alert: Bram Lindqvist was phished`."
        r = agent._runner
        payload: dict[str, Any] = {"person": person}
        if TRIAGE:
            prompt = TRIAGE_PROMPT.format(name=person["name"], pid=person["id"])
            payload.update(
                agent_workflow=r.workflow_name,
                triage_id=trace.workflow_id(session_id, trace.valid(traceparent)),
                triage_input=AgentWorkflowInput(
                    agent_config=r._get_agent_config(),
                    task_config=TaskConfig(description=prompt, expected_output=TRIAGE_EXPECTED, context=None),
                    messages=[Message(role=MessageRole.USER, content=prompt)],
                    session_id=session_id,
                    iteration=0,
                    max_iterations=r._max_iterations,
                ).to_dict(),
            )
        _begun_here.add(instance_id)
        if payload.get("triage_id"):
            from . import durable  # imported here: durable imports this module

            durable._begun_here.add(payload["triage_id"])  # started here, so not a recovery
        await asyncio.to_thread(world.set_incident, {"run": instance_id, "person": person, "status": "running"})
        await asyncio.to_thread(
            _client(agent).schedule_new_workflow, workflow=WORKFLOW_NAME, input=payload, instance_id=instance_id
        )
        log.info("incident start workflow=%s person=%s", instance_id, person["id"])
        status, cs, st = await _wait(agent, instance_id, "2 awaiting approval")
        if status in ("COMPLETED", "FAILED", "TERMINATED"):
            return _final(st)
        return plan_message(cs, person)

    if not inc:
        return "No incident is open. Start one with, for example: `alert: Bram Lindqvist was phished`."
    run = inc["run"]

    if kind == "status":
        if "wait" in text:  # `status wait`: stay until the run ends, then show the report
            _, _, st = await _wait(agent, run, None)
            return _final(st)
        return await _status_text(agent, inc)

    # approve / deny
    status, cs, st = await _state(agent, run)
    if status == "COMPLETED":
        return _final(st)
    if cs.get("phase") != "2 awaiting approval":
        return "Nothing is waiting for approval right now.\n\n" + await _status_text(agent, inc)
    mgr = ((cs.get("exposure") or {}).get("manager") or {}).get("name") or "the security lead"
    event = {"approved": kind == "approve", "by": f"{mgr} (typed in chat; the demo does not check who is typing)",
             "pace": SLOW_SECONDS if "slow" in text else 0}
    _begun_here.add(run)
    if kind == "approve" and "#crash" in text:
        if CRASH_DEMO:
            # `#crash`: after the third service move. `#crash-mint`: right after the replacement key is created.
            _crash_armed[run] = ["mint", 1] if "#crash-mint" in text else ["push", CRASH_AFTER_PUSHES]
        else:
            log.warning("#crash ignored: CRASH_DEMO is not set")
    agent._live.add(run)
    try:
        await asyncio.to_thread(_client(agent).raise_workflow_event, run, "approval", data=event)
        log.info("incident %s: %s", run, "approved" if event["approved"] else "denied")
        status, cs, st = await _wait(agent, run, None)
    finally:
        agent._live.discard(run)
    return _final(st)


async def _status_text(agent: Any, inc: dict) -> str:
    status, cs, st = await _state(agent, inc["run"])
    if status == "COMPLETED":
        return _final(st)
    doc = await asyncio.to_thread(world.snapshot)
    if cs.get("phase") == "2 awaiting approval":
        return plan_message(cs, inc["person"])
    where = cs.get("phase", "starting") + (f": {cs.get('key')}, {cs.get('step')}" if cs.get("step") else "")
    return (
        f"Incident for {inc['person']['name']} is {status.lower()} at phase [{where}].\n\n"
        + world.state_table(doc) + "\n\n" + world.requests_table(doc, inc["run"])
        + "\n\n" + await asyncio.to_thread(memory.graph_section, doc, inc["person"]["id"], inc["run"])
        + f"\n\nRun: `{inc['run']}`"
    )
