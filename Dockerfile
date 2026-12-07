# Python 3.12 (CrewAI and Diagrid's SDK need < 3.14) on Debian 13 (trixie).
FROM python:3.12-slim-trixie
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
WORKDIR /app

# Dependencies first (cached layer), from the lockfile, into /app/.venv.
# UV_NO_CACHE: keep uv's download cache out of the image (it doubled the size
# and ran Nasiko's build runner out of disk).
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_NO_CACHE=1
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .
RUN uv sync --frozen --no-dev \
 # a+rX: Nasiko (and Kubernetes generally) runs the container as an arbitrary
 # user (e.g. 65534). Everything must be world-readable; Relate reports an
 # unreadable graph only as "internal error".
 && chmod -R a+rX /app

# Nasiko runs containers on a READ-ONLY root filesystem.
#  ⚠ CrewAI needs at least ONE writable directory: importing it creates dirs under
#    HOME, and a dependency calls tempfile.gettempdir() at import time. On Nasiko,
#    deploy with `--writable` (gives /workspace + a /tmp tmpfs). Without it, the
#    container crash-loops. sre_agent/__init__.py points HOME and TMPDIR at the
#    first writable dir, or exits with a FATAL line saying so.
#  - no .pyc files at runtime (they were compiled at build time above)
#  - CrewAI telemetry off
#  - LiteLLM: use the bundled model cost map instead of downloading one
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    CREWAI_DISABLE_TELEMETRY=true OTEL_SDK_DISABLED=true \
    LITELLM_LOCAL_MODEL_COST_MAP=True \
    PORT=8000

USER 65534
EXPOSE 8000
CMD ["serve"]
