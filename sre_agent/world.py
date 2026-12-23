"""Orbital Keys: the SIMULATED identity and key service that RevokeGraph acts on.

Nothing here talks to a real identity provider or cloud. It is a small stand-in
with the properties that matter for the demo:

  - it lives OUTSIDE the agent's process, in Diagrid's key-value store, so
    killing the agent does not reset it (file backend for tests and the
    offline comparison);
  - every write carries an idempotency key. A request whose key was already
    applied changes nothing and returns the first result ("replayed");
  - it keeps a request log and an audit trail, so "what ran, and how many
    times" is read from the service, not from the agent's own story;
  - retiring a key that a service still uses is refused (409) unless forced,
    and a forced retire takes that service DOWN.

    uv run world            # print the current state
    uv run world reset      # back to the starting state
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

SEED = Path("data/seed/entities.json")
STORE = os.environ.get("WORLD_STORE_NAME", "kvstore")
DOC_KEY = os.environ.get("WORLD_KEY", "revokegraph-world")
FLAKY_ONCE = os.environ.get("WORLD_FLAKY_SERVICE", "svc-checkout")  # first push to it returns 503


class Transient(Exception):
    """A 503 from the key service: safe to retry."""


class Refused(Exception):
    """A 409 from the key service: the request would break something."""


# ------------------------------------------------------------------ storage
class _FileStore:
    def __init__(self, path: str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def read(self) -> dict:
        with self._lock:
            return json.loads(self.path.read_text()) if self.path.exists() else initial()

    def txn(self, fn: Callable[[dict], Any]) -> Any:
        with self._lock:
            doc = json.loads(self.path.read_text()) if self.path.exists() else None
            if doc is None:
                doc = initial()
            out = fn(doc)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(doc))
            return out


class _DaprStore:
    """Diagrid's managed key-value store through the Dapr state HTTP API."""

    def __init__(self) -> None:
        self.base = os.environ["DAPR_HTTP_ENDPOINT"].rstrip("/") + f"/v1.0/state/{STORE}"
        self.token = os.environ["DAPR_API_TOKEN"]
        self._lock = threading.Lock()

    def _call(self, method: str, url: str, body: bytes | None = None) -> tuple[int, bytes, str | None]:
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header("dapr-api-token", self.token)
        if body is not None:
            req.add_header("content-type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read(), r.headers.get("ETag")
        except urllib.error.HTTPError as e:
            return e.code, e.read(), None

    def _get(self) -> tuple[dict, str | None]:
        """The stored document and its ETag. Only "no such key" means a fresh start: any other
        answer must not be mistaken for an empty store, or the next write would erase the record."""
        for attempt in range(6):
            status, raw, etag = self._call("GET", f"{self.base}/{DOC_KEY}")
            if status == 200 and raw:
                return json.loads(raw), etag
            if status in (200, 204):
                return initial(), None
            if status != 429 and status < 500:
                break
            time.sleep(0.5 * (attempt + 1))
        raise RuntimeError(f"key-value store read failed: HTTP {status} {raw[:200]!r}")

    def read(self) -> dict:
        with self._lock:
            return self._get()[0]

    def txn(self, fn: Callable[[dict], Any]) -> Any:
        with self._lock:
            for _ in range(6):
                doc, etag = self._get()
                out = fn(doc)
                item: dict[str, Any] = {"key": DOC_KEY, "value": doc}
                if etag:
                    item.update(etag=etag.strip('"'), options={"concurrency": "first-write"})
                status, raw, _ = self._call("POST", self.base, json.dumps([item]).encode())
                if status < 300:
                    return out
                if status in (409, 412) or b"etag" in raw.lower():
                    continue  # someone else wrote first: read again and reapply
                raise RuntimeError(f"key-value store write failed: HTTP {status} {raw[:200]!r}")
            raise RuntimeError("key-value store: too many write conflicts")


_store: Any = None


def store() -> Any:
    global _store
    if _store is None:
        backend = os.environ.get("WORLD_BACKEND") or (
            "dapr" if os.environ.get("DAPR_HTTP_ENDPOINT") and os.environ.get("DAPR_API_TOKEN") else "file"
        )
        _store = _DaprStore() if backend == "dapr" else _FileStore(os.environ.get("WORLD_FILE", ".world/world.json"))
    return _store


def use_file(path: str) -> None:
    """Point this process at a file-backed world (tests, offline comparison)."""
    global _store
    _store = _FileStore(path)


# ------------------------------------------------------------------ the world
def initial() -> dict:
    """The starting state, from the same seed file the graph is built from."""
    seed = json.loads(SEED.read_text())
    acc = seed["access"]
    people = {p["id"]: p["name"] for p in seed["people"]}
    services = {s["id"]: s["name"] for s in seed["services"]}
    doc: dict[str, Any] = {
        "credentials": {
            c["id"]: {"name": c["name"], "owner": c["owner"], "kind": c["kind"], "status": "ACTIVE"}
            for c in acc["personalCredentials"]
        },
        "keys": {
            k["id"]: {"name": k["name"], "versions": {"v1": {"status": "ACTIVE", "by": "seed"}}}
            for k in acc["sharedKeys"]
        },
        "services": {},
        "people": people,
        "effects": {},
        "transient_seen": {},
        "requests": [],
        "audit": [],
        "incident": None,
    }
    for k in acc["sharedKeys"]:
        for sid in k["usedBy"]:
            doc["services"].setdefault(sid, {"name": services[sid], "keys": {}, "verified": {}})["keys"][k["id"]] = "v1"
    return doc


def _now() -> str:
    return time.strftime("%H:%M:%S", time.gmtime())


def _audit(doc: dict, run: str, event: str, target: str, detail: str = "") -> None:
    doc["audit"].append({"at": _now(), "run": run[-8:], "event": event, "target": target, "detail": detail})


def _apply(doc: dict, op: str, target: str, a: dict, run: str) -> dict:
    """Apply one write. Returns its result; raises Refused."""
    if op == "revoke_credential":
        c = doc["credentials"][target]
        c["status"] = "REVOKED"
        _audit(doc, run, "personal access revoked", c["name"])
        return {"status": "REVOKED"}
    if op == "flag_compromised":
        k = doc["keys"][target]
        v = a["version"]
        k["versions"][v]["status"] = "COMPROMISED"
        _audit(doc, run, "shared key marked compromised", f"{k['name']} {v}", a.get("why", ""))
        return {"version": v, "status": "COMPROMISED"}
    if op == "record_approval":
        _audit(doc, run, "rotation approved" if a.get("approved") else "rotation denied", target, f"by {a.get('by')}")
        return {"approved": bool(a.get("approved"))}
    if op == "mint":
        k = doc["keys"][target]
        v = f"v{len(k['versions']) + 1}"
        k["versions"][v] = {"status": "ISSUED", "by": run[-8:]}
        _audit(doc, run, "replacement key created", f"{k['name']} {v}")
        return {"version": v}
    if op == "push":
        s = doc["services"][target]
        s["keys"][a["key"]] = a["version"]
        s["verified"].pop(a["key"], None)
        _audit(doc, run, "service moved to new key", s["name"], f"{doc['keys'][a['key']]['name']} {a['version']}")
        return {"service": target, "version": a["version"]}
    if op == "verify":
        s = doc["services"][target]
        k = doc["keys"][a["key"]]
        ok = s["keys"].get(a["key"]) == a["version"] and k["versions"][a["version"]]["status"] != "RETIRED"
        if ok:
            s["verified"][a["key"]] = a["version"]
            _audit(doc, run, "health check passed", s["name"], f"{k['name']} {a['version']}")
        return {"service": target, "ok": ok}
    if op == "retire":
        k = doc["keys"][target]
        v = a["version"]
        still = [s["name"] for s in doc["services"].values() if s["keys"].get(target) == v]
        if still and not a.get("force"):
            raise Refused(f"{k['name']} {v} is still used by {', '.join(still)}")
        k["versions"][v]["status"] = "RETIRED"
        for other, meta in k["versions"].items():
            users = [s for s in doc["services"].values() if s["keys"].get(target) == other]
            if meta["status"] == "ISSUED" and users and all(s["verified"].get(target) == other for s in users):
                meta["status"] = "ACTIVE"
        _audit(doc, run, "old key retired", f"{k['name']} {v}", "FORCED while still in use" if still else "")
        return {"version": v, "status": "RETIRED"}
    raise ValueError(f"unknown operation {op}")


def act(op: str, target: str, idem: str, run: str, **a: Any) -> dict:
    """One write to the key service. Same idempotency key -> same result, applied once."""

    def fn(doc: dict) -> dict:
        row = {"n": len(doc["requests"]) + 1, "at": _now(), "op": op, "target": target, "idem": idem, "run": run[-8:]}
        doc["requests"].append(row)
        if idem in doc["effects"]:
            row["outcome"] = "replayed"
            return {**doc["effects"][idem], "replayed": True}
        if op == "push" and target == FLAKY_ONCE and not doc["transient_seen"].get(idem):
            doc["transient_seen"][idem] = True
            row["outcome"] = "503"
            return {"_error": "transient"}
        try:
            result = _apply(doc, op, target, a, run)
        except Refused as e:
            row["outcome"] = "409 refused"
            return {"_error": "refused", "why": str(e)}
        doc["effects"][idem] = result
        row["outcome"] = "applied"
        return {**result, "replayed": False}

    out = store().txn(fn)
    if out.get("_error") == "transient":
        raise Transient(f"503 from the key service on {op} {target}")
    if out.get("_error") == "refused":
        raise Refused(out["why"])
    return out


def snapshot() -> dict:
    return store().read()


def set_incident(incident: dict | None) -> None:
    store().txn(lambda doc: doc.__setitem__("incident", incident))


def reset() -> None:
    def fn(doc: dict) -> None:
        doc.clear()
        doc.update(initial())

    store().txn(fn)


def fresh_key() -> str:
    """What a careless client sends: a new idempotency key on every attempt."""
    return f"attempt-{uuid.uuid4().hex[:10]}"


# ------------------------------------------------------------------ reading it
def health(doc: dict) -> dict[str, str]:
    """A service is DOWN when a key it uses has been retired."""
    out = {}
    for s in doc["services"].values():
        down = [doc["keys"][k]["name"] for k, v in s["keys"].items() if doc["keys"][k]["versions"][v]["status"] == "RETIRED"]
        out[s["name"]] = f"DOWN (holds retired {', '.join(down)})" if down else "OK"
    return out


def checks(doc: dict, person_id: str, key_ids: list[str]) -> list[tuple[bool, str]]:
    """The declared end state, checked against the key service."""
    creds = [c for c in doc["credentials"].values() if c["owner"] == person_id]
    active = [c for c in creds if c["status"] != "REVOKED"]
    out = [(not active, f"Personal access revoked: {len(creds) - len(active)} of {len(creds)}")]
    for kid in key_ids:
        k = doc["keys"][kid]
        live = [v for v, m in k["versions"].items() if m["status"] in ("ACTIVE", "ISSUED")]
        exposed = [v for v, m in k["versions"].items() if m["status"] == "COMPROMISED"]
        users = [s for s in doc["services"].values() if kid in s["keys"]]
        on_live = [s for s in users if s["keys"][kid] in live and s["verified"].get(kid) == s["keys"][kid]]
        out.append((len(live) == 1, f"{k['name']}: exactly one live key ({', '.join(live) or 'none'})"))
        out.append((len(on_live) == len(users), f"{k['name']}: {len(on_live)} of {len(users)} services moved and healthy"))
        out.append((not exposed, f"{k['name']}: exposed key retired" if not exposed else f"{k['name']}: exposed key {', '.join(exposed)} still valid"))
    h = health(doc)
    down = [n for n, v in h.items() if v != "OK"]
    out.append((not down, "No service down" if not down else f"Services down: {', '.join(down)}"))
    return out


def request_summary(doc: dict, run: str | None = None) -> list[dict]:
    """Requests grouped by step: how many were sent, and what each did."""
    rows: dict[tuple[str, str], dict] = {}
    for r in doc["requests"]:
        if run and r["run"] != run[-8:]:
            continue
        key = (r["op"], r["target"])
        g = rows.setdefault(key, {"op": r["op"], "target": r["target"], "sent": 0, "applied": 0, "replayed": 0, "errors": []})
        g["sent"] += 1
        if r.get("outcome") == "applied":
            g["applied"] += 1
        elif r.get("outcome") == "replayed":
            g["replayed"] += 1
        else:
            g["errors"].append(r.get("outcome", "?"))
    return list(rows.values())


def names(doc: dict, target: str) -> str:
    for group in ("credentials", "keys", "services"):
        if target in doc[group]:
            return doc[group][target]["name"]
    return doc["people"].get(target, target)


def state_table(doc: dict) -> str:
    lines = ["| Shared key | Versions | Services and the version each holds |", "|---|---|---|"]
    for kid, k in doc["keys"].items():
        vers = ", ".join(f"{v} {m['status']}" for v, m in k["versions"].items())
        svcs = ", ".join(
            f"{s['name']} {s['keys'][kid]}{' ✓' if s['verified'].get(kid) == s['keys'][kid] else ''}"
            for s in doc["services"].values() if kid in s["keys"]
        )
        lines.append(f"| {k['name']} | {vers} | {svcs} |")
    creds = ", ".join(f"{c['name']}: {c['status']}" for c in doc["credentials"].values())
    h = health(doc)
    down = [f"{n}: {v}" for n, v in h.items() if v != "OK"]
    return "\n".join(lines) + f"\n\nPersonal credentials: {creds}\n\nService health: " + ("; ".join(down) if down else "all OK")


def requests_table(doc: dict, run: str | None = None) -> str:
    lines = ["| Step | Target | Requests sent | Applied | Answered from record | Errors |", "|---|---|---|---|---|---|"]
    for g in request_summary(doc, run):
        lines.append(
            f"| {g['op']} | {names(doc, g['target'])} | {g['sent']} | {g['applied']} | {g['replayed']} | {', '.join(g['errors']) or '-'} |"
        )
    return "\n".join(lines)


def main() -> None:
    import sys

    from dotenv import load_dotenv

    load_dotenv()
    if len(sys.argv) > 1 and sys.argv[1] == "reset":
        reset()
        print("Key service reset to its starting state.")
    doc = snapshot()
    print(state_table(doc))
    print()
    print(requests_table(doc))
    if doc["audit"]:
        print("\nAudit trail")
        for a in doc["audit"]:
            print(f"  {a['at']}  run …{a['run']}  {a['event']}: {a['target']} {a['detail']}".rstrip())


if __name__ == "__main__":
    main()
