/**
 * Two ways to run the same agent, picked with RUNNER:
 *
 *   RUNNER=direct   (default) plain Mastra `agent.generate` — no infra needed.
 *   RUNNER=durable  Diagrid Catalyst / Dapr Workflows: every model call and tool
 *                   call is a checkpointed activity, so a crash mid-turn resumes
 *                   instead of starting over. Run under `diagrid dev run`.
 *
 * Both keep a small per-thread history (user + assistant text) in memory so an
 * A2A contextId behaves like a conversation. Persisting that history (Dapr state
 * store, the Relate graph itself as agent memory, ...) is a good riff.
 */
import type { Agent } from '@mastra/core/agent';

import { AGENT_NAME, createAgent } from '../agent';
import { describeModel, resolveModel } from '../model';
import { graphTools } from '../tools/graph-tools';
import { rememberTurn, traceModelInvoker, traceTools } from './trace';

export type Turn = { prompt: string; threadId: string };
export type TurnResult = { text: string; status: string; iterations?: number; error?: string };

export interface AgentRuntime {
  readonly mode: 'direct' | 'durable';
  start(): Promise<void>;
  ask(turn: Turn): Promise<TurnResult>;
  shutdown(): Promise<void>;
}

const MAX_ITERATIONS = Number(process.env['MAX_ITERATIONS'] ?? 12);
const HISTORY_TURNS = 10;

type Msg = { role: 'user' | 'assistant'; content: string };
const histories = new Map<string, Msg[]>();

function remember(threadId: string, prompt: string, answer: string) {
  const h = histories.get(threadId) ?? [];
  h.push({ role: 'user', content: prompt }, { role: 'assistant', content: answer });
  histories.set(threadId, h.slice(-HISTORY_TURNS * 2));
}

/** One log line per step: tools called, and any tool that returned an error. */
function logTurn(res: { steps?: unknown[]; finishReason?: unknown; text?: string }) {
  if (process.env['LOG_TURNS'] === 'false') return;
  (res.steps ?? []).forEach((raw, i) => {
    const step = raw as { toolCalls?: { payload?: { toolName?: string }; toolName?: string }[]; toolResults?: { payload?: { result?: unknown; toolName?: string }; result?: unknown }[] };
    const tools = (step.toolCalls ?? []).map((t) => t.payload?.toolName ?? t.toolName).filter(Boolean);
    const errors = (step.toolResults ?? [])
      .map((t) => ({ name: t.payload?.toolName, out: t.payload?.result ?? t.result }))
      .filter(({ out }) => out && typeof out === 'object' && 'error' in (out as object))
      .map(({ name, out }) => {
        const o = out as { error: unknown; message?: unknown };
        // Mastra reports a failed tool as { error: true, message }; our tools as { error: '...' }.
        return `${name}: ${String(typeof o.error === 'string' ? o.error : (o.message ?? o.error)).slice(0, 300)}`;
      });
    const notes = (step.toolResults ?? [])
      .map((t) => t.payload?.result ?? t.result)
      .flatMap((out) => {
        const o = out as { hits?: unknown[]; mode?: string } | undefined;
        return o && Array.isArray(o.hits) ? [`hits=${o.hits.length} mode=${o.mode ?? '?'}`] : [];
      });
    console.log(
      `[turn] step ${i + 1}: ${tools.length ? tools.join(', ') : '(answer)'}` +
        `${notes.length ? ` ${notes.join(' ')}` : ''}${errors.length ? ` ERRORS ${errors.join(' | ')}` : ''}`,
    );
  });
  console.log(`[turn] finish=${String(res.finishReason)} steps=${res.steps?.length ?? 0} textLen=${res.text?.length ?? 0}`);
}

// ---------------------------------------------------------------- direct
class DirectRuntime implements AgentRuntime {
  readonly mode = 'direct' as const;
  private agent = createAgent();

  async start() {}

  async ask({ prompt, threadId }: Turn): Promise<TurnResult> {
    const history = histories.get(threadId) ?? [];
    const messages = [...history, { role: 'user', content: prompt }] as Parameters<Agent['generate']>[0];
    const res = await this.agent.generate(messages, {
      maxSteps: MAX_ITERATIONS,
    });
    logTurn(res);
    if (res.error) throw res.error instanceof Error ? res.error : new Error(String(res.error));
    if (!res.text && res.finishReason === 'tool-calls') {
      // Out of steps mid-research: one more call with tools disabled, so the
      // model answers from what it has gathered instead of returning nothing.
      const gathered = [...(messages as unknown[]), ...((res.response?.messages ?? []) as unknown[])];
      const final = await this.agent.generate(
        [...gathered, { role: 'user', content: 'You are out of tool calls. Answer now from the results above.' }] as Parameters<Agent['generate']>[0],
        { maxSteps: 1, toolChoice: 'none' },
      );
      console.log(`[turn] step budget (${MAX_ITERATIONS}) used up; final answer without tools: textLen=${final.text?.length ?? 0}`);
      if (final.text) {
        remember(threadId, prompt, final.text);
        return { text: final.text, status: 'COMPLETED', iterations: (res.steps?.length ?? 0) + 1 };
      }
    }
    if (!res.text) {
      return {
        text: '',
        status: 'NO_ANSWER',
        iterations: res.steps?.length,
        error: `model returned no text (finishReason=${res.finishReason}, steps=${res.steps?.length}/${MAX_ITERATIONS})`,
      };
    }
    remember(threadId, prompt, res.text);
    return { text: res.text, status: 'COMPLETED', iterations: res.steps?.length };
  }

  async shutdown() {}
}

// ---------------------------------------------------------------- durable
const DURABLE_HINT =
  'Durable mode needs a Dapr sidecar connected to Diagrid Catalyst. Start it through Diagrid instead:\n' +
  '    npm run durable:ask      (= diagrid dev run -f dev-catalyst.yaml --approve)\n' +
  '    npm run durable:serve    (= diagrid dev run -f dev-catalyst-a2a.yaml --approve)\n' +
  'First time? diagrid login, then see "Durable mode in 3 commands" in the README.\n' +
  'Or drop RUNNER=durable to run the same agent without durability.';

/** Where the Dapr SDK will look for the sidecar's gRPC API (same env vars it reads). */
function sidecarAddress(): { host: string; port: number; source: string } {
  const endpoint = process.env['DAPR_GRPC_ENDPOINT'];
  if (endpoint) {
    const u = new URL(endpoint.includes('://') ? endpoint : `http://${endpoint}`);
    const port = Number(u.port || (u.protocol === 'https:' ? 443 : 80));
    return { host: u.hostname, port, source: `DAPR_GRPC_ENDPOINT=${endpoint}` };
  }
  const port = Number(process.env['DAPR_GRPC_PORT'] ?? 50001);
  return { host: '127.0.0.1', port, source: process.env['DAPR_GRPC_PORT'] ? `DAPR_GRPC_PORT=${port}` : 'default port' };
}

/** Fail in <3s with a useful message instead of a gRPC stack trace. */
async function assertSidecarReachable(): Promise<void> {
  const { host, port, source } = sidecarAddress();
  const { connect } = await import('node:net');
  const ok = await new Promise<boolean>((resolve) => {
    const sock = connect({ host, port, timeout: 3000 });
    const done = (v: boolean) => { sock.destroy(); resolve(v); };
    sock.once('connect', () => done(true));
    sock.once('timeout', () => done(false));
    sock.once('error', () => done(false));
  });
  if (!ok) {
    throw new Error(`No Dapr sidecar reachable at ${host}:${port} (${source}).\n\n${DURABLE_HINT}`);
  }
}

class DurableRuntime implements AgentRuntime {
  readonly mode = 'durable' as const;
  // Typed loosely so the direct path never needs @diagrid/agent-mastra loaded.
  private runner: import('@diagrid/agent-mastra').DaprWorkflowAgentRunner | undefined;
  private dispose: (() => void) | undefined;

  private started = false;

  async start() {
    await assertSidecarReachable();
    const { DaprWorkflowAgentRunner } = await import('@diagrid/agent-mastra');
    this.runner = new DaprWorkflowAgentRunner({
      agent: createAgent(),
      name: AGENT_NAME,
      maxIterations: MAX_ITERATIONS,
      invokeTimeoutSeconds: Number(process.env['INVOKE_TIMEOUT_SECONDS'] ?? 300),
    });
    // Carry the A2A request's traceparent into the Dapr activities (see trace.ts).
    // Tools are wrapped before start(): the bridge builds its tool invokers then.
    traceTools(graphTools as never);
    this.runner.setModelInvoker(traceModelInvoker(this.runner.modelInvoker));
    this.dispose = this.runner.registerShutdownHandlers();
    await this.runner.start();
    this.started = true;
    console.log(`[durable] registered workflow "${this.runner.workflowName}"`);
  }

  async ask({ prompt, threadId }: Turn): Promise<TurnResult> {
    if (!this.runner) throw new Error('durable runtime not started');
    const forget = rememberTurn(threadId);
    let result;
    try {
      result = await this.runner.invoke({
        prompt,
        threadId,
        maxIterations: MAX_ITERATIONS,
        messages: histories.get(threadId) ?? [],
      });
    } finally {
      forget();
    }
    if (result.text) remember(threadId, prompt, result.text);
    return { text: result.text, status: String(result.status), iterations: result.iterations, error: result.error };
  }

  async shutdown() {
    this.dispose?.();
    if (!this.runner || !this.started) return; // nothing to stop
    try {
      await this.runner.shutdown();
    } catch (err) {
      // Don't let a noisy shutdown bury the real error (or a finished answer).
      console.warn(`[durable] shutdown warning: ${err instanceof Error ? err.message : String(err)}`);
    }
  }
}

export function createRuntime(): AgentRuntime {
  const mode = (process.env['RUNNER'] ?? 'direct').toLowerCase();
  console.log(`[runtime] mode=${mode} model=${describeModel(resolveModel())}`);
  if (mode === 'durable') return new DurableRuntime();
  if (mode === 'direct') return new DirectRuntime();
  throw new Error(`RUNNER must be "direct" or "durable", got "${mode}"`);
}
