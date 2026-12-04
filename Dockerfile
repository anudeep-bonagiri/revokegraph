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
EXPOSE 8000
CMD ["npx", "tsx", "src/a2a/server.ts"]
