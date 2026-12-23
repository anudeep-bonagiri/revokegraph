"""The cases that must not lose state or leave a stray key: a store that answers badly, and a run that fails."""

import json
from types import SimpleNamespace

import pytest

from sre_agent import revoke, world
from tests.test_kill_everywhere import PERSON, RUN, Runtime, play
from tests.test_revokegraph import ks  # noqa: F401


class FakeDapr(world._DaprStore):
    """Diagrid's store with scripted answers to GET. Writes land in `value`."""

    def __init__(self, value, gets=()):
        super().__init__()
        self.value, self.gets, self.posts = value, list(gets), 0

    def _call(self, method, url, body=None):
        if method == "GET":
            status = self.gets.pop(0) if self.gets else (200 if self.value else 204)
            return status, json.dumps(self.value).encode() if status == 200 else b"", '"1"' if status == 200 else None
        self.posts += 1
        self.value = json.loads(body)[0]["value"]
        return 204, b"", None


@pytest.fixture
def dapr(monkeypatch):
    monkeypatch.setenv("DAPR_HTTP_ENDPOINT", "http://store.test")
    monkeypatch.setenv("DAPR_API_TOKEN", "test")
    monkeypatch.setattr(world.time, "sleep", lambda s: None)
    yield lambda *a: monkeypatch.setattr(world, "_store", FakeDapr(*a)) or world._store


def used():
    doc = world.initial()
    doc["keys"]["key-stripe-prod"]["versions"]["v2"] = {"status": "ISSUED", "by": "x"}
    doc["effects"]["run:mint"] = {"version": "v2"}
    return doc


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_busy_store_is_retried_and_keeps_its_record(dapr, status):
    store = dapr(used(), [status])
    assert world.act("mint", "key-stripe-prod", "run:mint", "run")["replayed"] is True
    assert list(store.value["keys"]["key-stripe-prod"]["versions"]) == ["v1", "v2"]


@pytest.mark.parametrize("status", [400, 401, 403])
def test_a_refused_read_raises_and_writes_nothing(dapr, status):
    store = dapr(used(), [status])
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        world.act("mint", "key-stripe-prod", "run:other", "run")
    assert store.posts == 0


def test_reading_never_writes(dapr):
    store = dapr(used())
    assert "v2" in world.snapshot()["keys"]["key-stripe-prod"]["versions"]
    assert store.posts == 0


def test_an_empty_store_starts_from_the_seed(dapr):
    store = dapr(None)
    assert world.act("mint", "key-stripe-prod", "run:mint", "run")["version"] == "v2"
    assert store.posts == 1


def test_a_failed_check_stops_the_other_services_from_moving(ks, monkeypatch):
    """The first, lowest-tier service is the canary: if it fails on the new key, nothing else moves to it."""
    real = world._apply

    def failing(doc, op, target, a, run):
        return {"service": target, "ok": False} if (op, target) == ("verify", "svc-notify") else real(doc, op, target, a, run)

    monkeypatch.setattr(world, "_apply", failing)
    play(Runtime(), [], None)
    doc = world.snapshot()
    on = {s: doc["services"][s]["keys"]["key-stripe-prod"] for s in ("svc-notify", "svc-checkout", "svc-payments")}
    assert on == {"svc-notify": "v2", "svc-checkout": "v1", "svc-payments": "v1"}
    assert doc["keys"]["key-orders-ro"]["versions"]["v1"]["status"] == "RETIRED"  # the other key still rotates


@pytest.mark.parametrize("status,workflow", [("incomplete", "COMPLETED"), ("running", "FAILED")])
async def test_no_new_alert_over_an_unfinished_rotation(ks, monkeypatch, status, workflow):
    """Starting again would create a second replacement and lose track of the first."""
    world.set_incident({"run": RUN, "person": PERSON, "status": status})

    async def state(agent, run):
        return workflow, {}, None

    monkeypatch.setattr(revoke, "_state", state)
    out = await revoke.handle(SimpleNamespace(), ("alert", "alert: Bram was phished"), "s", None, "sre-new-1")
    assert "did not finish" in out and world.snapshot()["incident"]["run"] == RUN


def test_a_question_about_a_breach_is_not_an_alert():
    assert revoke.parse("was the breach in INC-103 fixed?") is None
    assert revoke.parse("Bram Lindqvist was phished")[0] == "alert"
