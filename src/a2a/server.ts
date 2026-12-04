/**
 * A2A server — exposes the agent over the Agent-to-Agent protocol so Nasiko
 * (or any A2A client / other agent) can discover and call it.
 *
 *   npm run serve                     # http://localhost:8000
 *   RUNNER=durable diagrid dev run -f dev-catalyst-a2a.yaml --approve
 *
 * Endpoints
 *   GET  /.well-known/agent-card.json   agent card (v1.0 or v0.3 shape, by A2A-Version header)
 *   POST /                              JSON-RPC: message/send, message/stream (v0.3)
 *                                                 SendMessage, SendStreamingMessage (v1.0)
 *   GET  /healthz                       liveness
 *
 * Nasiko's client tries the v0.3 method names first and falls back to v1.0;
 * `legacyCompat` makes one endpoint answer both.
 */
import '../env';
import './timestamps';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import express from 'express';

import { A2A_PROTOCOL_VERSION, AGENT_CARD_PATH, type AgentCard, Role, TaskState, type Message } from '@a2a-js/sdk';
import {
  AgentEvent,
  DefaultRequestHandler,
  InMemoryTaskStore,
  type AgentExecutor,
  type ExecutionEventBus,
  type RequestContext,
} from '@a2a-js/sdk/server';
import { agentCardHandler, jsonRpcHandler, UserBuilder } from '@a2a-js/sdk/server/express';
import { duplicateInterfacesForLegacy } from '@a2a-js/sdk/compat/v0_3';

import { createRuntime, type AgentRuntime } from '../runtime';
import { DEFAULT_GRAPH_PATH, read } from '../graph/db';

const PORT = Number(process.env['PORT'] ?? 8000);
const PUBLIC_URL = process.env['PUBLIC_URL'] ?? `http://localhost:${PORT}/`;

// ---------------------------------------------------------------- card
// AgentCard.json (repo root) is the single source of truth — Nasiko reads it at
// deploy time, and we serve the same identity + skills at runtime.
type CardFile = {
  name: string; description: string; version: string;
  provider?: { organization: string; url: string };
  skills: { id: string; name: string; description: string; tags: string[]; examples: string[] }[];
};
const cardFile: CardFile = JSON.parse(readFileSync(path.resolve('AgentCard.json'), 'utf8'));

const agentCard: AgentCard = {
  name: cardFile.name,
  description: cardFile.description,
  version: cardFile.version,
  provider: cardFile.provider,
  supportedInterfaces: duplicateInterfacesForLegacy(
    [{ url: PUBLIC_URL, protocolBinding: 'JSONRPC', tenant: '', protocolVersion: A2A_PROTOCOL_VERSION }],
    ['JSONRPC'],
  ),
  capabilities: { streaming: true, pushNotifications: false, extensions: [], extendedAgentCard: false },
  securitySchemes: {},
  securityRequirements: [],
  defaultInputModes: ['text/plain'],
  defaultOutputModes: ['text/plain'],
  skills: cardFile.skills.map((s) => ({
    ...s,
    inputModes: ['text/plain'],
    outputModes: ['text/plain'],
    securityRequirements: [],
  })),
  documentationUrl: '',
  signatures: [],
};

// ---------------------------------------------------------------- executor
const now = () => new Date().toISOString();

function textOf(message: Message): string {
  return message.parts
    .map((p) => (p.content?.$case === 'text' ? p.content.value : ''))
    .join('\n')
    .trim();
}

function agentMessage(text: string, taskId: string, contextId: string): Message {
  return {
    role: Role.ROLE_AGENT,
    messageId: crypto.randomUUID(),
    parts: [{ content: { $case: 'text', value: text }, metadata: undefined, filename: '', mediaType: 'text/plain' }],
    taskId,
    contextId,
    extensions: [],
    metadata: {},
    referenceTaskIds: [],
  };
}

class GraphAgentExecutor implements AgentExecutor {
  constructor(private readonly runtime: AgentRuntime) {}

  cancelTask = async (): Promise<void> => {
    // A turn is a single runtime call; cancellation is a riff (durable mode
    // could terminate the Dapr workflow instance).
  };

  async execute(ctx: RequestContext, bus: ExecutionEventBus): Promise<void> {
    const { taskId, contextId, userMessage } = ctx;
    const status = (state: TaskState, text?: string) =>
      bus.publish(
        AgentEvent.statusUpdate({
          taskId,
          contextId,
          status: { state, timestamp: now(), message: text ? agentMessage(text, taskId, contextId) : undefined },
          metadata: {},
        }),
      );

    bus.publish(
      AgentEvent.task(
        ctx.task ?? {
          id: taskId,
          contextId,
          status: { state: TaskState.TASK_STATE_SUBMITTED, timestamp: now(), message: undefined },
          artifacts: [],
          history: [userMessage],
          metadata: userMessage.metadata,
        },
      ),
    );
    status(TaskState.TASK_STATE_WORKING, 'Searching the knowledge graph…');

    try {
      const prompt = textOf(userMessage);
      if (!prompt) throw new Error('Send a text message with your question.');
      // contextId == conversation thread, so follow-up questions keep context.
      const res = await this.runtime.ask({ prompt, threadId: contextId });
      if (!res.text) throw new Error(res.error ?? `agent finished with status ${res.status}`);

      bus.publish(
        AgentEvent.artifactUpdate({
          taskId,
          contextId,
          artifact: {
            artifactId: crypto.randomUUID(),
            name: 'answer',
            description: 'The agent’s answer',
            parts: [{ content: { $case: 'text', value: res.text }, metadata: undefined, filename: '', mediaType: 'text/plain' }],
            metadata: undefined,
            extensions: [],
          },
          append: false,
          lastChunk: true,
          metadata: undefined,
        }),
      );
      status(TaskState.TASK_STATE_COMPLETED);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      console.error(`[a2a] task ${taskId} failed: ${msg}`);
      status(TaskState.TASK_STATE_FAILED, `Agent error: ${msg}`);
    } finally {
      bus.finished();
    }
  }
}

// ---------------------------------------------------------------- graph self-check
// Open the graph at boot and log the outcome, so a broken deploy says why in the
// platform's logs (tool errors otherwise only reach the model, never stdout).
{
  const os = await import('node:os');
  const ctx = `uid=${process.getuid?.()} cwd=${process.cwd()} arch=${process.arch} freemem=${Math.round(os.freemem() / 2 ** 20)}MiB`;
  try {
    const [row] = read('MATCH (n) RETURN count(n) AS nodes');
    console.log(`[graph] OK ${DEFAULT_GRAPH_PATH} nodes=${row?.['nodes']} (${ctx})`);
  } catch (err) {
    const e = err as Record<string, unknown>;
    console.error(
      `[graph] FAILED to open ${DEFAULT_GRAPH_PATH} (${ctx}): ${String(e['message'] ?? err)} ` +
        JSON.stringify({ code: e['code'], gqlStatus: e['gqlStatus'], stage: e['stage'], kind: e['kind'] }),
    );
  }
}

// ---------------------------------------------------------------- server
const runtime = createRuntime();
try {
  await runtime.start();
} catch (err) {
  console.error(`\n✖ ${err instanceof Error ? err.message : String(err)}`);
  process.exit(1);
}

const requestHandler = new DefaultRequestHandler(agentCard, new InMemoryTaskStore(), new GraphAgentExecutor(runtime));

const app = express();
app.get('/healthz', (_req, res) => {
  res.json({ ok: true, runner: runtime.mode });
});
app.use(`/${AGENT_CARD_PATH}`, agentCardHandler({ agentCardProvider: requestHandler, legacyCompat: { enabled: true } }));
// Older A2A clients look here.
app.use('/.well-known/agent.json', agentCardHandler({ agentCardProvider: requestHandler, legacyCompat: { enabled: true } }));
app.use('/', jsonRpcHandler({ requestHandler, userBuilder: UserBuilder.noAuthentication, legacyCompat: { enabled: true } }));

const server = app.listen(PORT, () => {
  console.log(`[a2a] ${agentCard.name} listening on ${PUBLIC_URL} (runner=${runtime.mode})`);
  console.log(`[a2a] card: ${PUBLIC_URL}${AGENT_CARD_PATH}`);
});
server.on('error', (err) => {
  console.error('[a2a] failed to start:', err);
  process.exit(1);
});

const stop = async () => {
  server.close();
  await runtime.shutdown();
  process.exit(0);
};
if (runtime.mode === 'direct') {
  // Durable mode installs its own handlers via registerShutdownHandlers().
  process.once('SIGINT', stop);
  process.once('SIGTERM', stop);
}
