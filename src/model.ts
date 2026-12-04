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
