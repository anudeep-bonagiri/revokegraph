# Debian-based on purpose: Relate's native library needs glibc (no Alpine/musl).
FROM node:22-slim
WORKDIR /app
ENV NODE_ENV=production

COPY package.json package-lock.json ./
# Installs the @relate/relate-linux-<arch> native package for the image's arch.
RUN npm ci --omit=dev --no-audit --no-fund

COPY --chown=node:node . .
USER node

ENV PORT=8000 RUNNER=direct

# OpenTelemetry auto-instrumentation (required on Nasiko):
#  - picks up the W3C `traceparent` from each inbound A2A request (http server)
#  - forwards it on outbound LLM calls made with fetch (undici), which is how
#    Nasiko's LLM router attributes tokens/cost to the user + session. Calls
#    WITHOUT it are rejected with 403.
#  - exports spans to the collector Nasiko injects via OTEL_* env vars.
ENV NODE_OPTIONS="--require @opentelemetry/auto-instrumentations-node/register" \
    OTEL_NODE_ENABLED_INSTRUMENTATIONS="http,undici"

EXPOSE 8000
# node --import tsx (not npx) so the instrumentation loads in the agent process itself.
CMD ["node", "--import", "tsx", "src/a2a/server.ts"]
