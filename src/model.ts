/**
 * Model selection. First match wins:
 *
 *  1. OLLAMA_ENDPOINT set   -> local Ollama model (OLLAMA_MODEL, default qwen3:8b)
 *  2. OPENAI_BASE_URL set   -> any OpenAI-compatible endpoint. Nasiko injects this
 *                              for deployed agents so LLM calls go through its
 *                              router (cost attribution, short-lived tokens).
 *  3. otherwise             -> a Mastra model-router string in MODEL
 *                              (default openai/gpt-5-mini). Mastra reads the
 *                              matching key, e.g. OPENAI_API_KEY or ANTHROPIC_API_KEY.
 */

export type ModelConfig =
  | string
  | { id: `${string}/${string}`; url: string; apiKey?: string; api?: 'chat' | 'responses' };

const DEFAULT_MODEL = 'openai/gpt-5-mini';

export function resolveModel(): ModelConfig {
  const env = process.env;
  if (env['OLLAMA_ENDPOINT']) {
    return { id: `ollama/${env['OLLAMA_MODEL'] ?? 'qwen3:8b'}`, url: env['OLLAMA_ENDPOINT'] };
  }
  const model = env['MODEL'] ?? DEFAULT_MODEL;
  if (env['OPENAI_BASE_URL']) {
    const id = (model.includes('/') ? model : `openai/${model}`) as `${string}/${string}`;
    return { id, url: env['OPENAI_BASE_URL'], apiKey: env['OPENAI_API_KEY'], api: 'chat' };
  }
  return model;
}

export function describeModel(m: ModelConfig): string {
  return typeof m === 'string' ? m : `${m.id} @ ${m.url}`;
}

/**
 * Provider options that set OpenAI reasoning effort, or undefined when it
 * shouldn't be sent.
 *
 * REASONING_EFFORT = minimal | low (default) | medium | high | none.
 * Sent only for reasoning models (gpt-5*, o1/o3/o4*): non-reasoning models such
 * as gpt-4.1-mini reject the parameter on OpenAI-compatible endpoints. On Nasiko
 * the real model comes from the attached llm-config; keep MODEL in step with it
 * (or set REASONING_EFFORT=none) so this guess is right.
 */
export function reasoningProviderOptions(): Record<string, Record<string, string>> | undefined {
  const effort = (process.env['REASONING_EFFORT'] ?? 'low').toLowerCase();
  if (effort === 'none' || effort === '') return undefined;
  if (!['minimal', 'low', 'medium', 'high'].includes(effort)) {
    throw new Error(`REASONING_EFFORT must be minimal, low, medium, high or none (got "${effort}")`);
  }
  const m = resolveModel();
  const id = typeof m === 'string' ? m : m.id;
  const [provider, ...rest] = id.split('/');
  const model = rest.join('/');
  if (!/^(gpt-5|o[134])/.test(model)) return undefined;
  // Keyed by provider name: the native OpenAI provider reads `openai`, an
  // OpenAI-compatible endpoint (Nasiko's router, OPENAI_BASE_URL) reads its own name.
  return { [provider!]: { reasoningEffort: effort } };
}
