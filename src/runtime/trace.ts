/**
 * Carry the inbound request's W3C `traceparent` into durable (Dapr) activities.
 *
 * Why: Nasiko's LLM router rejects (403) any agent LLM call that doesn't carry
 * the traceparent of the A2A request that caused it; that's how it attributes
 * tokens and cost to a user and session. In direct mode, OpenTelemetry's
 * auto-instrumentation propagates it for free (inbound http → outbound fetch).
 * In durable mode, model and tool calls run as Dapr activities triggered from
 * the workflow engine's gRPC stream, so the request's trace context is gone.
 *
 * How:
 *  1. When a turn starts (inside the A2A request), remember its traceparent
 *     by the turn's threadId.
 *  2. Wrap the runner's model invoker: model-activity inputs carry threadId,
 *     so restore that trace context around the call. The fetch to the LLM is
 *     then instrumented as a child span and carries the same trace id.
 *  3. Model outputs list the tool calls they requested. Remember each
 *     toolCallId → traceparent, and wrap tool.execute (the bridge only passes
 *     { toolCallId }) to restore the context for anything a tool fetches.
 *
 * Without OpenTelemetry enabled (no NODE_OPTIONS register), the API is a no-op
 * and nothing here changes behaviour. That's fine locally, where no router checks it.
 * Limitation: the maps live in memory, so activities replayed after a process
 * restart run without the original traceparent.
 */
import type { ModelInvoker } from '@diagrid/agent-mastra';
import { ROOT_CONTEXT, context, propagation } from '@opentelemetry/api';

const byThread = new Map<string, string>();
const byToolCall = new Map<string, string>();
const MAX_TOOL_CALLS = 10_000; // bound memory if a turn never finishes

/** The active traceparent (e.g. inside the A2A request handler), if any. */
export function currentTraceparent(): string | undefined {
  const carrier: Record<string, string> = {};
  propagation.inject(context.active(), carrier);
  return carrier['traceparent'];
}

/** Run fn inside the trace context described by traceparent (no-op if undefined). */
export function withTraceparent<T>(traceparent: string | undefined, fn: () => T): T {
  if (!traceparent) return fn();
  return context.with(propagation.extract(ROOT_CONTEXT, { traceparent }), fn);
}

/** Step 1: call around a turn. Returns a cleanup function. */
export function rememberTurn(threadId: string): () => void {
  const tp = currentTraceparent();
  if (tp) byThread.set(threadId, tp);
  return () => {
    if (byThread.get(threadId) === tp) byThread.delete(threadId);
  };
}

/** Step 2: wrap the runner's model invoker. */
export function traceModelInvoker(base: ModelInvoker): ModelInvoker {
  return async (input) => {
    const tp = byThread.get(input.threadId);
    const out = await withTraceparent(tp, () => base(input));
    if (tp) {
      for (const call of out.message?.toolCalls ?? []) byToolCall.set(call.id, tp);
      if (byToolCall.size > MAX_TOOL_CALLS) byToolCall.delete(byToolCall.keys().next().value!);
    }
    return out;
  };
}

type ExecutableTool = { execute?: (input: never, ctx?: { toolCallId?: string }) => unknown };

/** Step 3: wrap each tool's execute in place. Call BEFORE runner.start(). */
export function traceTools(tools: Record<string, ExecutableTool>): void {
  for (const tool of Object.values(tools)) {
    const original = tool.execute;
    if (!original || (original as { __traced?: boolean }).__traced) continue;
    const wrapped = (input: never, ctx?: { toolCallId?: string }) => {
      const id = ctx?.toolCallId;
      const tp = id ? byToolCall.get(id) : undefined;
      if (id) byToolCall.delete(id);
      return withTraceparent(tp, () => original.call(tool, input, ctx));
    };
    (wrapped as { __traced?: boolean }).__traced = true;
    tool.execute = wrapped;
  }
}
