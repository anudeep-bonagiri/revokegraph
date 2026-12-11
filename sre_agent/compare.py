"""What a careless retry does to the same key service, next to RevokeGraph's way.

    uv run compare

Runs offline against a file-backed copy of the simulated key service: no
Diagrid, no model, no workflow quota. Three responders rotate `stripe_prod`
and each is killed partway through. Careless A and RevokeGraph are killed right
after the key service applied the move of the third service, before the
responder recorded it. Careless B is killed earlier, after its first move.

  careless A  restarts the rotation from the top with new request ids
  careless B  assumes the rest were moved and forces the old key to retire
  RevokeGraph re-sends the interrupted step with the SAME idempotency key,
              then continues (this is what the Diagrid workflow does)
"""

from __future__ import annotations

import os
import tempfile

from . import access, world

RUN = "sre-compare-00000000"


def _push(svc: str, idem: str, key: str, version: str) -> None:
    try:
        world.act("push", svc, idem, RUN, key=key, version=version)
    except world.Transient:
        world.act("push", svc, idem, RUN, key=key, version=version)


def _until_kill(key: dict, ids) -> str:
    """Contain, create the replacement, move the services. The kill lands after the last move."""
    world.act("flag_compromised", key["id"], ids("flag"), RUN, version="v1", why="readable by the phished account")
    new = world.act("mint", key["id"], ids("mint"), RUN)["version"]
    for i, s in enumerate(key["services"]):
        _push(s["id"], ids(f"push:{s['id']}"), key["id"], new)
        if i < len(key["services"]) - 1:
            world.act("verify", s["id"], ids(f"verify:{s['id']}"), RUN, key=key["id"], version=new)
    return new  # <- process killed here: the last move is applied, nothing recorded it


def careless_a(key: dict) -> None:
    fresh = lambda step: world.fresh_key()  # noqa: E731
    _until_kill(key, fresh)
    # restart: no memory of the first attempt, so start the rotation again
    new = world.act("mint", key["id"], fresh("mint"), RUN)["version"]
    for s in key["services"]:
        _push(s["id"], fresh("push"), key["id"], new)
        world.act("verify", s["id"], fresh("verify"), RUN, key=key["id"], version=new)
    world.act("retire", key["id"], fresh("retire"), RUN, version="v1")


def careless_b(key: dict) -> None:
    fresh = lambda step: world.fresh_key()  # noqa: E731
    world.act("flag_compromised", key["id"], fresh("flag"), RUN, version="v1", why="readable by the phished account")
    new = world.act("mint", key["id"], fresh("mint"), RUN)["version"]
    first = key["services"][0]
    _push(first["id"], fresh("push"), key["id"], new)
    world.act("verify", first["id"], fresh("verify"), RUN, key=key["id"], version=new)
    # killed after the FIRST move. Its note said "moving services", and on restart it
    # assumes they are all done and retires the old key without checking.
    world.act("retire", key["id"], fresh("retire"), RUN, version="v1", force=True)


def revokegraph(key: dict) -> None:
    stable = lambda step: f"{RUN}:{step}:{key['id']}"  # noqa: E731
    new = _until_kill(key, stable)
    # restart: Diagrid re-runs the interrupted activity with the same key, then goes on
    last = key["services"][-1]
    _push(last["id"], stable(f"push:{last['id']}"), key["id"], new)
    world.act("verify", last["id"], stable(f"verify:{last['id']}"), RUN, key=key["id"], version=new)
    world.act("retire", key["id"], stable("retire"), RUN, version="v1")


def main() -> None:
    exp = access.exposure("p-bram")
    key = next(k for k in exp["keys"] if k["id"] == "key-stripe-prod")
    tmp = tempfile.mkdtemp(prefix="revokegraph-compare-")
    for name, fn in (("Careless A: restart from the top", careless_a),
                     ("Careless B: trust a stale note", careless_b),
                     ("RevokeGraph: same step, same idempotency key", revokegraph)):
        world.use_file(os.path.join(tmp, name.split(":")[0].replace(" ", "-") + ".json"))
        world.reset()
        fn(key)
        doc = world.snapshot()
        print(f"\n=== {name}")
        for ok, text in world.checks(doc, "p-bram", [key["id"]])[1:]:
            print(f"  {'PASS' if ok else 'FAIL'}  {text}")
        mints = sum(g["applied"] for g in world.request_summary(doc) if g["op"] == "mint")
        print(f"        replacement keys created: {mints}")


if __name__ == "__main__":
    main()
