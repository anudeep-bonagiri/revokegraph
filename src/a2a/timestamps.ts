/**
 * Prefix every console line in the server with an ISO timestamp.
 *
 * Platforms that collect raw container output (e.g. Nasiko) may stamp lines with
 * the time they were *fetched*, so an old warning looks current. Our own stamp
 * says when it actually happened. Import this first in the server only: the CLI
 * prints answers to stdout and shouldn't get timestamps.
 */
for (const level of ['log', 'info', 'warn', 'error'] as const) {
  const original = console[level].bind(console);
  console[level] = (...args: unknown[]) => original(`[${new Date().toISOString()}]`, ...args);
}
