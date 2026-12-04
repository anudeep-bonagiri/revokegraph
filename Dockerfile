# Debian 13 (trixie) on purpose: Relate's native library needs glibc >= 2.39
# (node:22-slim is Debian 12 with glibc 2.36; Alpine/musl is not supported).
FROM node:22-trixie-slim
WORKDIR /app
ENV NODE_ENV=production

COPY package.json package-lock.json ./
# Installs the @relate/relate-linux-<arch> native package for the image's arch.
RUN npm ci --omit=dev --no-audit --no-fund

COPY --chown=node:node . .
# Compile TypeScript at build time so the container runs plain `node`.
# Platforms like Nasiko run containers as an arbitrary user (e.g. 65534) on a
# read-only filesystem; tsx needs a writable /tmp cache and would crash there.
RUN npm run build && chmod -R a+rX /app
# a+rX: Nasiko (and Kubernetes generally) may run the container as a different
# user than `node`. Everything must be world-readable; data/orbital.rl is 0600
# locally, and Relate reports an unreadable file only as "internal error".
USER node

ENV PORT=8000 RUNNER=direct

# OpenTelemetry auto-instrumentation (required on Nasiko):
#  - picks up the W3C `traceparent` from each inbound A2A request (http server)
#  - forwards it on outbound LLM calls made with fetch (undici), which is how
#    Nasiko's LLM router attributes tokens/cost to the user + session. Calls
#    WITHOUT it are rejected with 403.
#  - exports spans to the collector Nasiko injects via OTEL_* env vars.
ENV NODE_OPTIONS="--require @opentelemetry/auto-instrumentations-node/register" \
    OTEL_NODE_ENABLED_INSTRUMENTATIONS="http,undici" \
    OTEL_NODE_RESOURCE_DETECTORS="env,host,os,process"

EXPOSE 8000
# Plain node (not npx/tsx): the OTel instrumentation loads in the agent process itself,
# and nothing needs to write to disk at runtime.
CMD ["node", "dist/server.mjs"]
