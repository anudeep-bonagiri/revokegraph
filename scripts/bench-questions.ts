/**
 * Benchmark questions with the facts each answer must contain (checked
 * against the graph). Shared by `npm run bench` and anything else that wants
 * to grade answers; importing this file runs nothing.
 */
export type Question = { id: string; prompt: string; expect: RegExp[] };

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
