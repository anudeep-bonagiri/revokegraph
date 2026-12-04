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
    remember(threadId, prompt, res.text);
    return { text: res.text, status: 'COMPLETED', iterations: res.steps?.length };
  }

  async shutdown() {}
}

// ---------------------------------------------------------------- durable
class DurableRuntime implements AgentRuntime {
  readonly mode = 'durable' as const;
  // Typed loosely so the direct path never needs @diagrid/agent-mastra loaded.
  private runner: import('@diagrid/agent-mastra').DaprWorkflowAgentRunner | undefined;
  private dispose: (() => void) | undefined;

  async start() {
    const { DaprWorkflowAgentRunner } = await import('@diagrid/agent-mastra');
    this.runner = new DaprWorkflowAgentRunner({
      agent: createAgent(),
      name: AGENT_NAME,
      maxIterations: MAX_ITERATIONS,
      invokeTimeoutSeconds: Number(process.env['INVOKE_TIMEOUT_SECONDS'] ?? 300),
    });
    this.dispose = this.runner.registerShutdownHandlers();
    await this.runner.start();
    console.log(`[durable] registered workflow "${this.runner.workflowName}"`);
  }

  async ask({ prompt, threadId }: Turn): Promise<TurnResult> {
    if (!this.runner) throw new Error('durable runtime not started');
    const result = await this.runner.invoke({
      prompt,
      threadId,
      maxIterations: MAX_ITERATIONS,
      messages: histories.get(threadId) ?? [],
    });
    if (result.text) remember(threadId, prompt, result.text);
    return { text: result.text, status: String(result.status), iterations: result.iterations, error: result.error };
  }

  async shutdown() {
    this.dispose?.();
    await this.runner?.shutdown();
  }
}

export function createRuntime(): AgentRuntime {
  const mode = (process.env['RUNNER'] ?? 'direct').toLowerCase();
  console.log(`[runtime] mode=${mode} model=${describeModel(resolveModel())}`);
  if (mode === 'durable') return new DurableRuntime();
  if (mode === 'direct') return new DirectRuntime();
  throw new Error(`RUNNER must be "direct" or "durable", got "${mode}"`);
}
