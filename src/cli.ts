/**
 * Ask the agent one question from the terminal.
 *
 *   npm run ask -- "Which team causes the most incidents, and who is on call for it?"
 *   RUNNER=durable diagrid dev run -f dev-catalyst.yaml --approve   # durable version
 */
import './env';
import { createRuntime } from './runtime';

const DEFAULT_QUESTION =
  'Orders are stuck in "preparing" again. What happened last time, which runbooks apply, ' +
  'and who is on call for the teams involved?';

const prompt = process.argv.slice(2).join(' ').trim() || process.env['PROMPT'] || DEFAULT_QUESTION;
const runtime = createRuntime();

try {
  await runtime.start();
  console.log(`\n> ${prompt}\n`);
  const res = await runtime.ask({ prompt, threadId: process.env['THREAD_ID'] ?? 'cli' });
  console.log(res.text || `(no answer — status ${res.status}${res.error ? `: ${res.error}` : ''})`);
  console.log(`\n[status=${res.status}${res.iterations !== undefined ? ` iterations=${res.iterations}` : ''}]`);
} catch (err) {
  console.error(`\n✖ ${err instanceof Error ? err.message : String(err)}`);
  process.exitCode = 1;
} finally {
  await runtime.shutdown();
}
