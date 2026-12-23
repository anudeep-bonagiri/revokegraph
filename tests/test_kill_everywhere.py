"""Kill the agent at every write step of a full RevokeGraph run and check it ends the same way.

Offline: file-backed key service, no Diagrid and no model. The real orchestrator
(`revoke.incident_workflow`) and the real activities it registers (`map_exposure`,
`key_service`, `final_report`) are run through a small stand-in for the Dapr workflow
runtime that follows its replay rule: after a restart the orchestrator runs again from
the top, every task with a recorded result gets that result back without running, and
the first task without one runs again with the same input (so the same idempotency key).

A kill is a lost result:
  after   the key service applied step k, the process died before the result was recorded
  before  the process died before step k reached the key service
  backoff the key service answered step k with a 503, the process died before the retry
"""

from __future__ import annotations

import tempfile
from types import SimpleNamespace

import pytest

from sre_agent import access, revoke, world
from tests.test_revokegraph import ks  # noqa: F401  the existing file-backed key service fixture

RUN = "sre-kill-22222222"  # the workflow instance id: the same before and after a restart
PERSON = {"id": "p-bram", "name": "Bram Lindqvist"}
APPROVAL = {"approved": True, "by": "Ada Okafor (test)", "pace": 0}
CHECKOUT = world.FLAKY_ONCE  # checkout-api: the first move to it is a 503


class Killed(Exception):
    """The process died here."""


class Runtime:
    """Stands in for Dapr's workflow runtime: registry, recorded history, retry policy."""

    def __init__(self) -> None:
        self.workflows: dict = {}
        self.activities: dict = {}
        revoke.register(self)  # the real registration: workflow and activities by name

    def register_workflow(self, fn, name):
        self.workflows[name] = fn

    def register_activity(self, fn, name):
        self.activities[name] = fn


class Ctx:
    """Stands in for DaprWorkflowContext: every call returns a task the driver resolves."""

    def __init__(self, instance_id: str) -> None:
        self.instance_id = instance_id
        self.is_replaying = False
        self.custom_status = None

    def set_custom_status(self, s):
        self.custom_status = s

    def call_activity(self, name, *, input=None, retry_policy=None):
        return ("activity", name, input, retry_policy)

    def wait_for_external_event(self, name, timeout=None):
        return ("event", name, None, None)

    def create_timer(self, fire_at):
        return ("timer", None, None, None)

    def call_child_workflow(self, *a, **kw):
        raise AssertionError("no triage child workflow offline")


def play(rt: Runtime, history: list, kill: tuple[int, str] | None, writes: list | None = None):
    """One process lifetime. Replays `history`, then runs on until the workflow ends or `kill` fires.

    kill = (k, mode): k is the 1-based write step (key_service call), mode is before/after/backoff.
    """
    ctx = Ctx(RUN)
    gen = rt.workflows[revoke.WORKFLOW_NAME](ctx, {"person": PERSON})
    pos, write_no, value = 0, 0, None
    try:
        while True:
            kind, name, inp, policy = gen.send(value)
            if kind == "activity" and name == "key_service":
                write_no += 1
                if writes is not None and pos >= len(history):
                    writes.append(inp)
            if pos < len(history):
                value = history[pos]  # recorded: answered from history, nothing runs
            else:
                ctx.is_replaying = False
                value = run_task(rt, kind, name, inp, policy, kill if (kind, name) == ("activity", "key_service") and kill and kill[0] == write_no else None)
                history.append(value)
            pos += 1
    except StopIteration as done:
        return done.value


def run_task(rt, kind, name, inp, policy, kill):
    if kind == "event":
        return APPROVAL
    if kind == "timer":
        return None
    mode = kill[1] if kill else None
    if mode == "before":
        raise Killed
    attempts = policy.max_number_of_attempts if policy else 1  # the workflow's real RetryPolicy
    for attempt in range(1, attempts + 1):
        try:
            out = rt.activities[name](SimpleNamespace(workflow_id=RUN, task_id=attempt), inp)
            break
        except world.Transient:
            if mode == "backoff":
                raise Killed  # died while waiting to retry the 503
            if attempt == attempts:
                raise
    if mode == "after":
        raise Killed  # applied by the key service, never recorded
    return out


def _clean_steps() -> list[dict]:
    """The write steps of one full run without a kill, read from the real workflow."""
    saved = world._store
    with tempfile.TemporaryDirectory() as d:
        world.use_file(f"{d}/world.json")
        world.reset()
        writes: list = []
        play(Runtime(), [], None, writes)
    world._store = saved
    return writes


STEPS = _clean_steps()
IDS = [f"{i + 1:02d}-{s['op']}-{s['idem'].split(':', 1)[1]}" for i, s in enumerate(STEPS)]
CHECKOUT_MOVES = [i + 1 for i, s in enumerate(STEPS) if s["op"] == "push" and s["target"] == CHECKOUT]


def assert_converged(out: dict) -> dict:
    doc = world.snapshot()
    key_ids = [k["id"] for k in access.exposure(PERSON["id"])["keys"]]
    failed = [text for ok, text in world.checks(doc, PERSON["id"], key_ids) if not ok]
    assert failed == [], world.state_table(doc)
    for kid in key_ids:
        versions = doc["keys"][kid]["versions"]
        live = [v for v, m in versions.items() if m["status"] in ("ACTIVE", "ISSUED")]
        assert len(live) == 1, f"{kid}: live versions {live}"
        assert all(m["status"] == "RETIRED" for v, m in versions.items() if v != live[0]), f"{kid}: {versions}"
    assert all(h == "OK" for h in world.health(doc).values()), world.health(doc)
    twice = [(g["op"], g["target"], g["applied"]) for g in world.request_summary(doc, RUN) if g["applied"] > 1]
    assert twice == [], f"applied more than once: {twice}"
    applied = {(g["op"], g["target"]) for g in world.request_summary(doc, RUN) if g["applied"] == 1}
    assert applied == {(s["op"], s["target"]) for s in STEPS}, "a step was never applied"
    assert out["status"] == "completed" and "shared keys rotated" in out["final_response"]
    return doc


def kill_and_restart(k: int, mode: str) -> dict:
    rt, history = Runtime(), []
    with pytest.raises(Killed):
        play(rt, history, (k, mode))
    assert sum(1 for h in history if isinstance(h, dict) and "replayed" in h) == k - 1  # steps 1..k-1 recorded
    out = play(Runtime(), history, None)  # a new process: same instance id, same recorded history
    return assert_converged(out)


def test_the_write_steps_are_the_full_run():
    ops = [s["op"] for s in STEPS]
    exp = access.exposure(PERSON["id"])
    per_key = []
    for k in exp["keys"]:
        per_key += ["mint"] + ["push", "verify"] * len(k["services"]) + ["retire"]
    assert ops == ["revoke_credential"] * len(exp["personal"]) + ["flag_compromised"] * len(exp["keys"]) + ["record_approval"] + per_key
    assert len(STEPS) == 20 and CHECKOUT_MOVES == [10]
    assert len({s["idem"] for s in STEPS}) == len(STEPS)


def test_no_kill_converges(ks):
    assert_converged(play(Runtime(), [], None))


@pytest.mark.parametrize("k", range(1, len(STEPS) + 1), ids=IDS)
def test_kill_after_the_key_service_applied_step(ks, k):
    """Play 1..k, send k again (same idempotency key), play the rest."""
    doc = kill_and_restart(k, "after")
    step = STEPS[k - 1]
    rows = [r for r in doc["requests"] if r["idem"] == step["idem"]]
    assert [r["outcome"] for r in rows if r["outcome"] != "503"] == ["applied", "replayed"]


@pytest.mark.parametrize("k", range(1, len(STEPS) + 1), ids=IDS)
def test_kill_before_the_key_service_applied_step(ks, k):
    """Play 1..k-1, then play from k."""
    doc = kill_and_restart(k, "before")
    step = STEPS[k - 1]
    rows = [r for r in doc["requests"] if r["idem"] == step["idem"]]
    assert [r["outcome"] for r in rows if r["outcome"] != "503"] == ["applied"]


@pytest.mark.parametrize("k", CHECKOUT_MOVES)
def test_checkout_503_lands_on_the_re_sent_move(ks, k):
    """Killed before the checkout-api move reached the key service: the re-sent move gets the 503."""
    rt, history = Runtime(), []
    with pytest.raises(Killed):
        play(rt, history, (k, "before"))
    idem = STEPS[k - 1]["idem"]
    assert [r for r in world.snapshot()["requests"] if r["idem"] == idem] == []  # never sent before the kill
    out = play(Runtime(), history, None)
    doc = assert_converged(out)
    assert [r["outcome"] for r in doc["requests"] if r["idem"] == idem] == ["503", "applied"]


@pytest.mark.parametrize("k", CHECKOUT_MOVES)
def test_kill_between_the_checkout_503_and_its_retry(ks, k):
    """The first move got the 503, the process died in the backoff, the re-sent move applies once."""
    doc = kill_and_restart(k, "backoff")
    idem = STEPS[k - 1]["idem"]
    assert [r["outcome"] for r in doc["requests"] if r["idem"] == idem] == ["503", "applied"]


def test_a_failed_health_check_is_not_reported_as_rotated(ks, monkeypatch):
    """One service fails its check: the old key stays, and the report says the rotation is unfinished."""
    real = world._apply

    def failing(doc, op, target, a, run):
        return {"service": target, "ok": False} if (op, target) == ("verify", "svc-payments") else real(doc, op, target, a, run)

    monkeypatch.setattr(world, "_apply", failing)
    world.set_incident({"run": RUN, "person": PERSON, "status": "running"})
    text = play(Runtime(), [], None)["final_response"]
    doc = world.snapshot()
    assert doc["keys"]["key-stripe-prod"]["versions"]["v1"]["status"] == "COMPROMISED"  # not retired
    assert "rotation NOT finished" in text and "shared keys rotated" not in text
    assert doc["incident"]["status"] == "incomplete"
