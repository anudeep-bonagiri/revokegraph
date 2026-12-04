/**
 * Time and grade the bench questions against your DEPLOYED agent on Nasiko,
 * end to end through `nasiko chat` (Nasiko's proxy + LLM router included).
 *
 *   npm run bench:nasiko                       # agent graph-sre-agent
 *   NASIKO_AGENT=my-agent npm run bench:nasiko
 *
 * Needs the nasiko CLI signed in. Each question runs in a fresh conversation (--new).
 * The model is whatever your attached llm-config says (nasiko llm-config get <agent>).
 */
import { execFileSync } from 'node:child_process';

import { QUESTIONS } from './bench-questions';

const agent = process.env['NASIKO_AGENT'] ?? 'graph-sre-agent';
const only = process.env['BENCH_ONLY']?.split(',');
const questions = only ? QUESTIONS.filter((q) => only.includes(q.id)) : QUESTIONS;

const times: number[] = [];
const scores: number[] = [];
for (const q of questions) {
  const t0 = Date.now();
  let out = '';
  try {
    out = execFileSync('nasiko', ['chat', '--agent', agent, '--new', q.prompt], { encoding: 'utf8', timeout: 300_000, stdio: ['ignore', 'pipe', 'pipe'] });
  } catch (e) {
    const err = e as { stdout?: string; stderr?: string; message?: string };
    out = `${err.stdout ?? ''}${err.stderr ?? err.message ?? ''}`;
  }
  const seconds = (Date.now() - t0) / 1000;
  const missing = q.expect.filter((re) => !re.test(out));
  const score = (q.expect.length - missing.length) / q.expect.length;
  times.push(seconds);
  scores.push(score);
  const error = out.match(/(Error|✗)[^\n]*/)?.[0];
  console.log(
    `${q.id.padEnd(14)} ${seconds.toFixed(1).padStart(6)}s  score=${Math.round(score * 100)}%` +
      (missing.length ? `  missing: ${missing.map((m) => m.source).join(' ')}` : '') +
      (error ? `  ${error.slice(0, 140)}` : ''),
  );
}
const sorted = [...times].sort((a, b) => a - b);
const median = sorted.length % 2 ? sorted[(sorted.length - 1) / 2]! : (sorted[sorted.length / 2 - 1]! + sorted[sorted.length / 2]!) / 2;
console.log(
  `\n${agent}: median ${median.toFixed(1)}s, max ${sorted.at(-1)!.toFixed(1)}s, ` +
    `score ${Math.round((scores.reduce((a, b) => a + b, 0) / scores.length) * 100)}%, ` +
    `perfect ${scores.filter((s) => s === 1).length}/${scores.length}`,
);
