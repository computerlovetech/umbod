import { z } from 'zod';
import { usageSummarySchema } from '#lib/usage/usage-schemas.js';

const timestamp = z.iso.datetime({ offset: true }).refine((value): boolean => /(?:Z|\+00:00)$/.test(value));
const text = z.string().min(1);
const exact = text.refine((value): boolean => !!value.trim() && Array.from(value).length <= 1024);
const continuation = text.max(16384);
const id = text.refine((value): boolean => !['.', '..'].includes(value) && !/[\0/\\\p{Surrogate}]/u.test(value));
const count = z.int().nonnegative();
const limit = z.int().min(1).max(100);
const coverage = z.enum(['complete', 'partial', 'unavailable']);
const signal = z.enum(['logs', 'metrics', 'traces']);
const dimension = z.enum(['harness', 'variant', 'agent', 'provider', 'model', 'tool', 'outcome', 'operation', 'day']);
export type Dimension = z.infer<typeof dimension>;
const filters = z.strictObject({
  harness: exact, variant: exact, conversation_id: id, agent: exact, provider: exact, model: exact,
  operation: exact, outcome: exact, tool: exact
}).partial();
export type Filters = z.infer<typeof filters>;
const range = { from: timestamp, to: timestamp };
const selection = { ...range, ...filters.shape, snapshot: continuation.optional() };
const paged = { ...selection, limit: limit.optional(), cursor: continuation.optional() };

function valid(query: Filters & { from: string; to: string; cursor?: string; snapshot?: string }): boolean {
  const duration = Date.parse(query.to) - Date.parse(query.from);
  return duration > 0 && duration <= 90 * 86400000 && (!query.variant || !!query.harness)
    && (!query.model || !!query.provider) && (!query.cursor || !!query.snapshot);
}

const mcpTimestamp = z.string().toUpperCase().pipe(z.iso.datetime({ offset: true }))
  .refine((value): boolean => /T\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)$/.test(value));

function subMillisecondMicros(value: string): number {
  const fraction = value.match(/\.(\d+)/)?.[1] ?? '';
  return Number(fraction.padEnd(6, '0').slice(3, 6));
}

function elapsedMicros(from: string, to: string): number {
  const milliseconds = Date.parse(to) - Date.parse(from);
  return milliseconds * 1000 + subMillisecondMicros(to) - subMillisecondMicros(from);
}

export function usageDates(from: string, to: string): { start: number; end: number } {
  const start = Math.floor(Date.parse(from) / 86400000) * 86400000;
  const exclusiveEnd = Date.parse(to) + Number(subMillisecondMicros(to) > 0);
  const end = Math.ceil(exclusiveEnd / 86400000) * 86400000;
  return { start, end };
}

export const requests = {
  harnesses: z.strictObject({}),
  summary: z.strictObject({ ...paged, group_by: dimension.optional() }).refine(valid)
    .refine((query): boolean => !query.cursor || !!query.group_by),
  operations: z.strictObject({ ...paged, order: z.enum(['asc', 'desc']).optional() }).refine(valid),
  operation: z.strictObject({ id, snapshot: continuation.optional() }),
  conversations: z.strictObject({ ...paged, q: z.string().refine((q): boolean => Array.from(q).length <= 128).optional() }).refine(valid),
  conversation: z.strictObject({ ...selection, id }).refine(valid),
  collection: z.strictObject({ ...range, signal: signal.optional() }).refine(valid),
  mcp: z.strictObject({ from: mcpTimestamp, to: mcpTimestamp }).refine(({ from, to }): boolean => {
    const duration = elapsedMicros(from, to);
    return duration > 0 && duration <= 90 * 86400000000;
  })
};

const harness = z.strictObject({
  id: text, display_name: text, variants: z.array(text), version: text.nullable(),
  icon_key: text.nullable(), supported_dimensions: z.array(text).nullable()
});
export type Harness = z.infer<typeof harness>;
const measure = z.strictObject({
  value: z.number().nonnegative().nullable(), unit: text, coverage,
  samples: z.strictObject({ known: count, eligible: count }).refine(({ known, eligible }): boolean => known <= eligible).nullable()
});
export type Measure = z.infer<typeof measure>;
const usage = z.strictObject({
  input_tokens: measure, output_tokens: measure, total_tokens: measure,
  cache_read_input_tokens: measure, cache_write_input_tokens: measure, reasoning_output_tokens: measure, costs: z.null()
});
export type Usage = z.infer<typeof usage>;
const totals = z.strictObject({
  operations: count, conversations: count, agent_invocations: count, tool_executions: count,
  skill_activations: count, permissions: count, failure_rate: z.number().min(0).max(1).nullable(),
  outcomes: z.strictObject({ success: count, error: count, blocked: count, cancelled: count, timed_out: count, unknown: count }),
  duration_ms: measure, usage
});
export type Totals = z.infer<typeof totals>;
const operation = z.strictObject({
  id, harness, kind: text, event_time: timestamp, time_basis: text, outcome: text, variant: text.nullable(),
  conversation_id: id.nullable(), agent: text.nullable(), provider: text.nullable(), model: text.nullable(),
  response_model: text.nullable(), tool: text.nullable(), duration_ms: z.number().nonnegative().nullable(), parent_id: id.nullable()
});
export type Operation = z.infer<typeof operation>;
const conversation = z.strictObject({
  id, display_reference: text, harness, variant: text.nullable(), first_seen_at: timestamp, last_seen_at: timestamp, totals
});
const group = z.strictObject({ key: text, label: text, filters: filters.extend({ from: timestamp.optional(), to: timestamp.optional() }), totals });
export type Group = z.infer<typeof group>;
const projection = { snapshot: text, as_of: timestamp, coverage };
const windowSchema = z.strictObject({ start: timestamp, end: timestamp });
const windowed = { ...projection, window: windowSchema };
const page = { ...windowed, limit, next_cursor: text.nullable() };

const collection = z.strictObject({
  archive_mode: z.enum(['disabled', 'logs_only', 'all_signals']), as_of: timestamp, window: windowSchema,
  coverage: z.enum(['partial', 'unavailable']), gaps: z.literal('unavailable'),
  harness_attribution: z.literal('unavailable'), dispositions: z.literal('unavailable'),
  receipts: z.array(z.strictObject({
    signal, state: z.enum(['pending', 'processing', 'completed', 'failed']), count: z.int().positive(),
    first_receipt_at: timestamp, last_receipt_at: timestamp
  })),
  last_receipt_at: timestamp.nullable(), oldest_pending_age_seconds: z.number().nonnegative().nullable()
});

export const responses = {
  harnesses: z.strictObject({ ...projection, items: z.array(harness) }),
  summary: z.strictObject({ ...page, totals, items: z.array(group).max(100) }),
  operations: z.strictObject({ ...page, items: z.array(operation).max(100) }),
  operation: z.strictObject({ ...projection, operation, usage, related_ids: z.array(id) }),
  conversations: z.strictObject({ ...page, items: z.array(conversation).max(100) }),
  conversation: z.strictObject({ ...windowed, conversation }),
  collection,
  mcp: z.strictObject({ as_of: timestamp, summary: usageSummarySchema })
    .refine(({ as_of, summary }): boolean => elapsedMicros(as_of, summary.as_of) === 0)
};
