"""Graph SRE agent: CrewAI + Diagrid Catalyst (durable) + Relate GraphRAG, served over A2A."""

import os
import tempfile

try:  # load .env before any module reads the environment; real env vars win
    from dotenv import load_dotenv

    load_dotenv(override=False)
except ImportError:
    pass


def _writable(path: str | None) -> bool:
    try:
        return bool(path) and os.path.isdir(path) and os.access(path, os.W_OK)
    except OSError:
        return False


def _readonly_fs_guard() -> None:
    """CrewAI creates per-user directories under HOME (tracing consent, a
    credentials key) as soon as it is imported. Nasiko runs containers as an
    arbitrary user on a read-only filesystem, where that crashes the import.
    If HOME isn't writable, move HOME to the first writable temp location."""
    if _writable(os.path.expanduser("~")):
        return
    for d in (os.environ.get("TMPDIR"), "/tmp", "/dev/shm", tempfile.gettempdir()):
        if _writable(d):
            os.environ["HOME"] = os.path.join(d, "home")
            os.makedirs(os.environ["HOME"], exist_ok=True)
            return
    print(
        "WARNING: no writable directory (HOME, /tmp, /dev/shm). CrewAI needs one; "
        "mount a writable volume and set HOME to it.",
        flush=True,
    )

os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
_readonly_fs_guard()
