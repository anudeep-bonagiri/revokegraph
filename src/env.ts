/**
 * Load .env (if present) before anything reads process.env. Import this first.
 * Real environment variables win over .env values.
 */
try {
  process.loadEnvFile('.env');
} catch {
  // no .env — fine
}
