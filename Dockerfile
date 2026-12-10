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
# CrewAI creates directories under HOME when imported, and Nasiko (Free) gives the
# container NO writable path at runtime. So import the agent once here, at build
# time, with the runtime HOME: CrewAI creates exactly the dirs it wants, and at
# runtime mkdir(exist_ok=True) finds them. sre_agent/__init__.py also points
# tempfile at /app/.home/tmp. (The generated crewai/credentials/secret.key is
# CrewAI's local key for CrewAI+ logins; this agent never uses it.)
ENV HOME=/app/.home CREWAI_STORAGE_DIR=graph-sre-agent
RUN uv sync --frozen --no-dev \
 && mkdir -p /app/.home/tmp \
 && OPENAI_API_KEY=build .venv/bin/python -c "import sre_agent.server; from sre_agent.agent import create_agent; create_agent()" \
 # a+rX: Nasiko (and Kubernetes generally) runs the container as an arbitrary
 # user (e.g. 65534). Everything must be world-readable; Relate reports an
 # unreadable graph only as "internal error".
 && chmod -R a+rX /app

# Nasiko runs containers on a READ-ONLY root filesystem with nothing writable
# (on the Free plan; "Persistent storage"/--writable needs a paid plan). So:
#  - the HOME dirs above are created at build time
#  - no .pyc files at runtime (compiled at build time)
#  - CrewAI telemetry/tracing off; LiteLLM uses its bundled model cost map
# The agent's own OTel spans go to the collector named by the OTEL_* variables
# Nasiko injects (sre_agent/telemetry.py).
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    CREWAI_DISABLE_TELEMETRY=true \
    LITELLM_LOCAL_MODEL_COST_MAP=True \
    PORT=8000

USER 65534
EXPOSE 8000
CMD ["serve"]
