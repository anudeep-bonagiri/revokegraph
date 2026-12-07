"""The one place that talks to Relate.

The agent only ever opens the graph READ-ONLY: Relate refuses writes on a
read-only handle, and any number of read-only handles may share one `.rl`
file. Tools get plain-JSON rows back (see `sanitize`), so results are safe to
hand to an LLM and to checkpoint as Dapr activity output.

Relate handles are thread-affine (using one from another thread raises
WrongThread), and Dapr runs workflow activities on worker threads, so each
thread lazily opens its own read-only handle.
"""

from __future__ import annotations

import datetime as dt
import os
import threading
from pathlib import Path
from typing import Any

import relate

GRAPH_PATH = Path(os.environ.get("GRAPH_PATH", "data/orbital.rl")).resolve()
# Hard caps so one tool call can't flood the model's context window.
MAX_ROWS = int(os.environ.get("GRAPH_MAX_ROWS", "50"))
STATEMENT_TIMEOUT_MS = int(os.environ.get("GRAPH_TIMEOUT_MS", "5000"))

Row = dict[str, Any]
_local = threading.local()


def graph() -> relate.Database:
    """This thread's read-only handle on the graph, opened on first use."""
    db = getattr(_local, "db", None)
    if db is not None:
        return db
    if not GRAPH_PATH.exists():
        raise RuntimeError(
            f"Graph not found at {GRAPH_PATH}. Run `uv run graph-build` first (or set GRAPH_PATH)."
        )
    if not os.access(GRAPH_PATH, os.R_OK):
        # Relate itself only says "internal error" for an unreadable file.
        raise RuntimeError(
            f"Graph at {GRAPH_PATH} is not readable by this process (uid {os.getuid()}). "
            "Make it world-readable (chmod -R a+rX), e.g. when a container runs as a different user."
        )
    db = relate.Database(str(GRAPH_PATH), read_only=True)
    db.set_statement_timeout(STATEMENT_TIMEOUT_MS)
    _local.db = db
    return db


def read(cypher: str, params: dict[str, Any] | None = None, limit: int = MAX_ROWS) -> list[Row]:
    """Run a read query and return sanitized, row-capped results."""
    result = graph().execute(cypher, params or {})
    return [sanitize(r) for r in result.data[:limit]]


def assert_read_only(cypher: str, params: dict[str, Any] | None = None) -> None:
    """Guard for LLM-written Cypher: plan it with EXPLAIN (never executes) and
    refuse anything the planner doesn't classify as a pure read. The handle is
    read-only anyway; this just gives the model a clear, early error."""
    plan = graph().execute(f"EXPLAIN {cypher}", params or {})
    if plan.query_type != "r":
        raise ValueError(
            f'Only read queries are allowed (planner classified this as "{plan.query_type}"). Use MATCH/RETURN.'
        )


_DROP_KEYS = {"embedding"}
_MAX_STRING = 1500


def sanitize(v: Any) -> Any:
    """Turn Relate's typed values into small, plain JSON."""
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, str):
        return v if len(v) <= _MAX_STRING else v[:_MAX_STRING] + "…"
    if isinstance(v, (dt.date, dt.datetime, dt.time)):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        if len(v) > 32 and all(isinstance(x, (int, float)) for x in v):
            return f"[{len(v)} numbers]"  # almost certainly an embedding
        return [sanitize(x) for x in v[:MAX_ROWS]]
    if isinstance(v, dict):
        return {k: sanitize(x) for k, x in v.items() if k not in _DROP_KEYS}
    if isinstance(v, relate.Node):
        return {"_labels": list(v.labels), **sanitize(dict(v.properties))}
    if isinstance(v, relate.Relationship):
        return {"_type": v.type, **sanitize(dict(v.properties))}
    if isinstance(v, relate.Path):
        return {"nodes": sanitize(list(v.nodes)), "relationships": sanitize(list(v.relationships))}
    return str(v)
