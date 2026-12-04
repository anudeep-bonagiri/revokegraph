/**
 * Benchmark the agent: speed, tokens and answer quality across models.
 *
 *   npm run bench                                          # default model set
 *   npm run bench -- openai/gpt-4.1-mini openai/gpt-5-mini@low
 *   BENCH_RUNS=3 BENCH_ONLY=oncall,blast npm run bench
 *
 * Model ids are Mastra model-router ids (keys come from .env, e.g. OPENAI_API_KEY).
 * Append @minimal|@low|@medium|@high to set OpenAI reasoning effort (gpt-5 family).
 *
 * Each question lists facts the answer must contain (regexes checked against
 * the graph). Score = facts found / facts expected. Add your own questions,
 * especially after changing the graph, the tools or the instructions, to check
 * that answers don't get worse.
 */
import '../src/env';
import { Agent } from '@mastra/core/agent';

import { INSTRUCTIONS } from '../src/agent';
import { graphTools } from '../src/tools/graph-tools';

type Question = { id: string; prompt: string; expect: RegExp[] };

export const QUESTIONS: Question[] = [
  {
    id: 'stuck',
    prompt:
      'Orders are stuck in "preparing" again. What happened last time, which runbooks apply, ' +
      'and who is on call for the teams involved?',
    // INC-104; both runbooks; current on-call for Platform, Dough and Wheels.
    expect: [/INC-104/, /kafka.?consumer.?lag/i, /oven.?schedule.?backlog/i, /Gus Thorne/, /Dolores Ruiz/, /Emeka Nwosu/],
  },
  {
    id: 'oncall',
    prompt: 'Who is on call for the team that owns checkout-api?',
    expect: [/Ada Okafor/, /Crust/],
  },
  {
    id: 'blast',
    prompt: 'If redis-sessions goes down, what breaks, and has that happened before?',
    // Upstream within 3 hops: auth-svc, promo-engine, storefront-web, checkout-api. Past incident: INC-103.
    expect: [/auth-svc/, /promo-engine/, /storefront-web/, /checkout-api/, /INC-103/],
  },
  {
    id: 'top-team',
    prompt: 'Which team owns the root cause of the most incidents, and which incidents were they?',
    expect: [/Platform/, /INC-101/, /INC-103/, /INC-104/],
  },
  {
    id: 'double-charge',
    prompt: 'What caused customers to be charged twice, and which runbook was used?',
    expect: [/INC-105/, /idempotency/i, /payments.?processor.?degraded/i],
  },
];

const DEFAULT_MODELS = ['openai/gpt-5-mini', 'openai/gpt-5-mini@low', 'openai/gpt-4.1-mini'];
const EFFORTS = new Set(['minimal', 'low', 'medium', 'high']);

const models = process.argv.slice(2).length ? process.argv.slice(2) : (process.env['BENCH_MODELS']?.split(',') ?? DEFAULT_MODELS);
const runs = Number(process.env['BENCH_RUNS'] ?? 1);
const only = process.env['BENCH_ONLY']?.split(',');
const questions = only ? QUESTIONS.filter((q) => only.includes(q.id)) : QUESTIONS;
const maxSteps = Number(process.env['MAX_ITERATIONS'] ?? 12);

type Row = { model: string; question: string; seconds: number; steps: number; tokens: number; reasoning: number; score: number; missing: string };

function parse(spec: string): { id: string; effort?: string } {
  const [id, effort] = spec.split('@');
  if (effort && !EFFORTS.has(effort)) throw new Error(`Unknown reasoning effort "@${effort}" in ${spec}`);
  return { id: id!, effort };
}

const rows: Row[] = [];
for (const spec of models) {
  const { id, effort } = parse(spec.trim());
  const agent = new Agent({ id: 'bench', name: 'bench', instructions: INSTRUCTIONS, model: id, tools: graphTools });
  for (const q of questions) {
    for (let r = 0; r < runs; r++) {
      const t0 = Date.now();
      try {
        const res = await agent.generate(q.prompt, {
          maxSteps,
          ...(effort ? { providerOptions: { openai: { reasoningEffort: effort } } } : {}),
        });
        const missing = q.expect.filter((re) => !re.test(res.text ?? ''));
        rows.push({
          model: spec,
          question: q.id,
          seconds: (Date.now() - t0) / 1000,
          steps: res.steps?.length ?? 0,
          tokens: res.totalUsage?.totalTokens ?? 0,
          reasoning: res.totalUsage?.reasoningTokens ?? 0,
          score: (q.expect.length - missing.length) / q.expect.length,
          missing: missing.map((m) => m.source).join(' '),
        });
      } catch (err) {
        rows.push({ model: spec, question: q.id, seconds: (Date.now() - t0) / 1000, steps: 0, tokens: 0, reasoning: 0, score: 0, missing: `ERROR: ${err instanceof Error ? err.message.slice(0, 80) : String(err)}` });
      }
      const last = rows.at(-1)!;
      console.log(`${spec.padEnd(26)} ${q.id.padEnd(14)} ${last.seconds.toFixed(1).padStart(6)}s  steps=${last.steps}  score=${Math.round(last.score * 100)}%${last.missing ? `  missing: ${last.missing}` : ''}`);
    }
  }
}

// ---------------------------------------------------------------- summary per model
const median = (xs: number[]) => {
  const s = [...xs].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m]! : (s[m - 1]! + s[m]!) / 2;
};
const round = (n: number, d = 1) => Math.round(n * 10 ** d) / 10 ** d;

console.log('\nSummary (per model, across questions and runs)');
console.table(
  models.map((spec) => {
    const mine = rows.filter((r) => r.model === spec);
    return {
      model: spec,
      'median s': round(median(mine.map((r) => r.seconds))),
      'max s': round(Math.max(...mine.map((r) => r.seconds))),
      'avg steps': round(mine.reduce((a, r) => a + r.steps, 0) / mine.length),
      'avg tokens': Math.round(mine.reduce((a, r) => a + r.tokens, 0) / mine.length),
      'avg reasoning tok': Math.round(mine.reduce((a, r) => a + r.reasoning, 0) / mine.length),
      'score %': Math.round((mine.reduce((a, r) => a + r.score, 0) / mine.length) * 100),
      'perfect answers': `${mine.filter((r) => r.score === 1).length}/${mine.length}`,
    };
  }),
);
