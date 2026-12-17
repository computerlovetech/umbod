import { SchemaValidationError, type Transport } from '#lib/admin/infrastructure/transport.js';
import type { z } from 'zod';
import type { ActivityApi, Report } from '../domain/activity-api.js';
import { requests, responses, usageDates } from '../domain/activity-schemas.js';

type Parameters = Record<string, string | number | undefined>;

type Response = Report<keyof ActivityApi>;

function matches(query: Parameters, result: Response): boolean {
  if ('snapshot' in result && query.snapshot && result.snapshot !== query.snapshot) return false;
  if ('operation' in result && result.operation.id !== query.id) return false;
  if ('conversation' in result && result.conversation.id !== query.id) return false;
  if ('window' in result) {
    const { start, end } = result.window;
    return Date.parse(start) === Date.parse(String(query.from)) && Date.parse(end) === Date.parse(String(query.to));
  }
  if ('summary' in result) {
    const { range } = result.summary;
    const dates = usageDates(String(query.from), String(query.to));
    return Date.parse(range.start) === dates.start && Date.parse(range.end) === dates.end;
  }
  return true;
}

function read<Q extends Parameters, R extends Response>(transport: Transport, resource: string, input: z.ZodType<Q>, output: z.ZodType<R>):
  (query: Q, signal: AbortSignal) => Promise<R> {
  return async (query, signal): Promise<R> => {
    const parsed = input.safeParse(query);
    if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
    const { id, ...fields } = parsed.data;
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(fields)) {
      if (value !== undefined) params.set(key, String(value));
    }
    const path = '/me/activity/' + resource + (id ? '/' + encodeURIComponent(id) : '') + (params.size ? '?' + params.toString() : '');
    return await transport.request({
      method: 'GET', path, signal,
      outputSchema: output.refine((value): boolean => matches(parsed.data, value), 'Unexpected activity selection')
    });
  };
}

export function createActivityApi(transport: Transport): ActivityApi {
  return {
    harnesses: read(transport, 'harnesses', requests.harnesses, responses.harnesses),
    summary: read(transport, 'summary', requests.summary, responses.summary),
    operations: read(transport, 'operations', requests.operations, responses.operations),
    operation: read(transport, 'operations', requests.operation, responses.operation),
    conversations: read(transport, 'conversations', requests.conversations, responses.conversations),
    conversation: read(transport, 'conversations', requests.conversation, responses.conversation),
    collection: read(transport, 'collection', requests.collection, responses.collection),
    mcp: read(transport, 'mcp/summary', requests.mcp, responses.mcp)
  };
}
