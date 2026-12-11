"""RevokeGraph: the access graph, the simulated key service, and the careless-retry comparison.

All offline: a file-backed key service, no Diagrid and no model.
"""

import pytest

from sre_agent import access, compare, revoke, world

RUN = "sre-test-11111111"


@pytest.fixture
def ks(tmp_path):
    world.use_file(str(tmp_path / "world.json"))
    world.reset()
    yield world
    world._store = None


def stripe():
    return next(k for k in access.exposure("p-bram")["keys"] if k["id"] == "key-stripe-prod")


def test_exposure_follows_included_roles():
    exp = access.exposure("p-bram")
    assert [c["id"] for c in exp["personal"]] == ["cred-bram-pat", "cred-bram-sso", "cred-bram-vpn"]
    assert exp["manager"]["name"] == "Ada Okafor"
    keys = {k["id"]: k for k in exp["keys"]}
    # Bram holds neither secret-reader role directly: both come through crust-engineers.
    assert keys["key-stripe-prod"]["roles"] == ["crust-engineers"]
    assert keys["key-stripe-prod"]["via"] == ["payments-secrets-readers"]
    assert [s["name"] for s in keys["key-stripe-prod"]["services"]] == ["notifications-svc", "checkout-api", "payments-gateway"]
    assert exp["keys"][0]["id"] == "key-stripe-prod"  # unlocks the critical asset, so it sorts first


def test_someone_without_roles_exposes_no_shared_keys():
    assert access.exposure("p-chen")["keys"] == []


def test_find_person():
    assert access.find_person("alert: Bram Lindqvist was phished")["id"] == "p-bram"
    assert access.find_person("ALERT, bram clicked a phishing link")["id"] == "p-bram"
    assert access.find_person("alert: nobody we know") is None


def test_same_idempotency_key_applies_once(ks):
    a = ks.act("mint", "key-stripe-prod", f"{RUN}:mint", RUN)
    b = ks.act("mint", "key-stripe-prod", f"{RUN}:mint", RUN)
    assert a["version"] == b["version"] == "v2"
    assert b["replayed"] is True
    assert list(ks.snapshot()["keys"]["key-stripe-prod"]["versions"]) == ["v1", "v2"]


def test_fresh_key_creates_a_second_replacement(ks):
    ks.act("mint", "key-stripe-prod", ks.fresh_key(), RUN)
    ks.act("mint", "key-stripe-prod", ks.fresh_key(), RUN)
    assert list(ks.snapshot()["keys"]["key-stripe-prod"]["versions"]) == ["v1", "v2", "v3"]


def test_first_push_to_checkout_is_a_503_then_succeeds(ks):
    ks.act("mint", "key-stripe-prod", f"{RUN}:mint", RUN)
    with pytest.raises(world.Transient):
        ks.act("push", "svc-checkout", f"{RUN}:push", RUN, key="key-stripe-prod", version="v2")
    assert ks.act("push", "svc-checkout", f"{RUN}:push", RUN, key="key-stripe-prod", version="v2")["replayed"] is False
    assert ks.snapshot()["services"]["svc-checkout"]["keys"]["key-stripe-prod"] == "v2"


def test_retire_is_refused_while_a_service_still_holds_the_key(ks):
    with pytest.raises(world.Refused):
        ks.act("retire", "key-stripe-prod", f"{RUN}:retire", RUN, version="v1")
    assert ks.snapshot()["keys"]["key-stripe-prod"]["versions"]["v1"]["status"] == "ACTIVE"


def _end_state(fn):
    fn(stripe())
    doc = world.snapshot()
    return doc, dict((text.split(":")[-1].strip() if False else text, ok) for ok, text in world.checks(doc, "p-bram", ["key-stripe-prod"]))


def test_careless_restart_leaves_two_live_keys(ks):
    doc, checks = _end_state(compare.careless_a)
    live = [v for v, m in doc["keys"]["key-stripe-prod"]["versions"].items() if m["status"] in ("ACTIVE", "ISSUED")]
    assert live == ["v2", "v3"]  # v2 is valid and nothing tracks it
    assert not all(checks.values())


def test_careless_stale_note_takes_services_down(ks):
    doc, _ = _end_state(compare.careless_b)
    down = [n for n, v in world.health(doc).items() if v != "OK"]
    assert sorted(down) == ["checkout-api", "payments-gateway"]


def test_revokegraph_converges_after_the_same_kill(ks):
    doc, checks = _end_state(compare.revokegraph)
    assert all(ok for text, ok in checks.items() if "Personal" not in text)
    pushes = [g for g in world.request_summary(doc) if g["op"] == "push" and g["target"] == "svc-payments"][0]
    assert (pushes["sent"], pushes["applied"], pushes["replayed"]) == (2, 1, 1)
    assert sum(g["applied"] for g in world.request_summary(doc) if g["op"] == "mint") == 1


def test_plan_order_takes_the_models_order_only_for_real_keys():
    keys = [{"id": "key-stripe-prod"}, {"id": "key-orders-ro"}]
    assert revoke.plan_order(keys, "risk notes\nORDER: key-orders-ro, key-stripe-prod") == ["key-orders-ro", "key-stripe-prod"]
    assert revoke.plan_order(keys, "ORDER: key-made-up, key-orders-ro") == ["key-orders-ro", "key-stripe-prod"]
    assert revoke.plan_order(keys, "no order line") == ["key-stripe-prod", "key-orders-ro"]


def test_chat_commands():
    assert revoke.parse("alert: Bram Lindqvist was phished")[0] == "alert"
    assert revoke.parse("approve slow")[0] == "approve"
    assert revoke.parse("deny")[0] == "deny"
    assert revoke.parse("status")[0] == "status"
    assert revoke.parse("reset")[0] == "reset"
    assert revoke.parse("Who is on call for checkout-api?") is None


def test_graph_memory_is_rebuilt_from_the_record_after_a_restart(ks, tmp_path, monkeypatch):
    from sre_agent import memory

    monkeypatch.setenv("MEMORY_DIR", str(tmp_path))
    run = compare.RUN
    ks.set_incident({"run": run, "person": {"id": "p-bram", "name": "Bram Lindqvist"}, "status": "running"})
    for c in access.exposure("p-bram")["personal"]:
        ks.act("revoke_credential", c["id"], f"{run}:revoke:{c['id']}", run)
    key = stripe()
    stable = lambda step: f"{run}:{step}:{key['id']}"  # noqa: E731
    new = compare._until_kill(key, stable)  # killed after the third move
    memory.reset()
    before = memory.sync(ks.snapshot())
    assert memory.still_reachable("p-bram", run) == {"keys": ["orders_db_readonly", "stripe_prod"], "credentials": []}
    memory.reset()  # the new pod starts from a fresh copy and remembers nothing
    assert memory.edges(run) == []
    assert memory.sync(ks.snapshot()) == before  # the same edges come back from the record
    last = key["services"][-1]
    compare._push(last["id"], stable(f"push:{last['id']}"), key["id"], new)
    ks.act("verify", last["id"], stable(f"verify:{last['id']}"), run, key=key["id"], version=new)
    ks.act("retire", key["id"], stable("retire"), run, version="v1")
    memory.sync(ks.snapshot())
    assert memory.still_reachable("p-bram", run)["keys"] == ["orders_db_readonly"]
    assert memory.sync(ks.snapshot()) == memory.sync(ks.snapshot())  # repeating it adds nothing
