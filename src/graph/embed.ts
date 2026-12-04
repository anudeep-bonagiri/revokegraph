/**
 * Embedders for the vector layer of the graph.
 *
 *  - `hash`   (default) — zero-dependency feature-hashing of word unigrams and
 *              bigrams. Not "semantic", but deterministic, offline, and good
 *              enough to demo vector search. Replace me!
 *  - `openai` — text-embedding-3-small via the OpenAI API (or any
 *              OpenAI-compatible endpoint in OPENAI_BASE_URL).
 *
 * Build time and query time MUST use the same embedder; the build script
 * records which one it used on the graph's :Meta node and the search tool
 * reads it back from there.
 */

export interface Embedder {
  readonly name: string;
  readonly dims: number;
  embed(texts: string[]): Promise<number[][]>;
}

const HASH_DIMS = 256;

function fnv1a(s: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

const STOP = new Set('the a an and or of to in on for is are was were be by with at as it its this that from into our we'.split(' '));

export const hashEmbedder: Embedder = {
  name: 'hash',
  dims: HASH_DIMS,
  async embed(texts) {
    return texts.map((t) => {
      const v = new Array<number>(HASH_DIMS).fill(0);
      const toks = t.toLowerCase().match(/[a-z0-9][a-z0-9-]*/g)?.filter((w) => !STOP.has(w)) ?? [];
      const feats = [...toks, ...toks.slice(1).map((w, i) => `${toks[i]}_${w}`)];
      for (const f of feats) {
        const h = fnv1a(f);
        const i = h % HASH_DIMS;
        v[i] = (v[i] ?? 0) + (h & 0x80000000 ? -1 : 1);
      }
      const norm = Math.hypot(...v) || 1;
      return v.map((x) => x / norm);
    });
  },
};

export const openaiEmbedder: Embedder = {
  name: 'openai',
  dims: 1536,
  async embed(texts) {
    const key = process.env['OPENAI_API_KEY'];
    if (!key) throw new Error('EMBEDDER=openai needs OPENAI_API_KEY');
    const base = (process.env['OPENAI_BASE_URL'] ?? 'https://api.openai.com/v1').replace(/\/$/, '');
    const res = await fetch(`${base}/embeddings`, {
      method: 'POST',
      headers: { 'content-type': 'application/json', authorization: `Bearer ${key}` },
      body: JSON.stringify({ model: 'text-embedding-3-small', input: texts }),
    });
    if (!res.ok) throw new Error(`OpenAI embeddings failed: ${res.status} ${await res.text()}`);
    const json = (await res.json()) as { data: { embedding: number[] }[] };
    return json.data.map((d) => d.embedding);
  },
};

export function embedderByName(name: string | null | undefined): Embedder {
  switch (name ?? 'hash') {
    case 'hash':
      return hashEmbedder;
    case 'openai':
      return openaiEmbedder;
    default:
      throw new Error(`Unknown embedder "${name}" (expected "hash" or "openai")`);
  }
}
