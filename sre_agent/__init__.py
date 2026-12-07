"""Graph SRE agent: CrewAI + Diagrid Catalyst (durable) + Relate GraphRAG, served over A2A."""

import os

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
    if _writable(os.path.expanduser("~")) and _writable(os.environ.get("TMPDIR") or "/tmp"):
        return
    for d in (os.environ.get("TMPDIR"), "/tmp", "/dev/shm", "/workspace"):
        if _writable(d):
            os.environ["TMPDIR"] = d  # tempfile.gettempdir() only tries /tmp, /var/tmp, /usr/tmp, cwd
            os.environ["HOME"] = os.path.join(d, "home")
            os.makedirs(os.environ["HOME"], exist_ok=True)
            return
    # Nothing is writable (Nasiko Free: read-only root, no /tmp). Fall back to the
    # directories the image created at build time (see Dockerfile): mkdir with
    # exist_ok succeeds on a read-only filesystem when the directory exists, and
    # tempfile.gettempdir() returns tempfile.tempdir without testing it.
    import tempfile

    home = os.environ.get("SRE_AGENT_RO_HOME", "/app/.home")
    os.environ["HOME"] = home
    os.environ["TMPDIR"] = tempfile.tempdir = os.path.join(home, "tmp")


os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
_readonly_fs_guard()
