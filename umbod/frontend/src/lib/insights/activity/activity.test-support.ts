import { vi, type Mock } from 'vitest';
import { usageSummaryFixture } from '#lib/dashboard/usage-fixtures.test-support.js';
import type { ActivityApi, Report } from './domain/activity-api.js';
import type { Harness, Measure, Operation, Totals } from './domain/activity-schemas.js';

export const harness: Harness = {
  id: 'fourth', display_name: 'Fourth harness', variants: ['CLI'], version: null,
  icon_key: 'https://invalid.test/artwork', supported_dimensions: null
};
export const snapshot = { snapshot: 's1', as_of: '2026-11-09T12:00:00Z', coverage: 'partial' } as const;
export const page = {
  ...snapshot, window: { start: '2026-11-03T00:00:00Z', end: '2026-11-10T00:00:00Z' }, limit: 20, next_cursor: null
};
const missing: Measure = { value: null, unit: 'tokens', coverage: 'unavailable', samples: null };
export function activityTotals(count: number): Totals {
  return {
    operations: count, tool_executions: count, agent_invocations: 0, conversations: 0,
    skill_activations: 0, permissions: 0, failure_rate: null,
    outcomes: { success: count, blocked: 0, error: 0, cancelled: 0, timed_out: 0, unknown: 0 },
    duration_ms: { ...missing, unit: 'ms' },
    usage: {
      input_tokens: { unit: 'tokens', value: 0, coverage: 'partial', samples: { known: 1, eligible: 2 } },
      output_tokens: missing, total_tokens: missing, reasoning_output_tokens: missing,
      cache_read_input_tokens: missing, cache_write_input_tokens: missing, costs: null
    }
  };
}
export const operation: Operation = {
  id: 'one', harness, kind: 'execute_tool', tool: 'read', event_time: snapshot.as_of, time_basis: 'start',
  outcome: 'success', variant: 'CLI', conversation_id: null, agent: null, provider: null,
  model: null, response_model: null, duration_ms: null, parent_id: null
};

type MockActivity = { [K in keyof ActivityApi]: Mock<ActivityApi[K]> };

export function dashboardActivityApi(count: number): MockActivity {
  const totals = activityTotals(count);
  const collection: Report<'collection'> = {
    as_of: snapshot.as_of, window: page.window, archive_mode: 'disabled', receipts: [], last_receipt_at: null,
    oldest_pending_age_seconds: null, coverage: 'unavailable', dispositions: 'unavailable',
    gaps: 'unavailable', harness_attribution: 'unavailable'
  };
  return {
    harnesses: vi.fn<ActivityApi['harnesses']>().mockResolvedValue({ ...snapshot, items: [harness] }),
    summary: vi.fn<ActivityApi['summary']>().mockResolvedValue({ ...page, totals, items: [] }),
    operations: vi.fn<ActivityApi['operations']>().mockResolvedValue({ ...page, items: [] }),
    operation: vi.fn<ActivityApi['operation']>().mockResolvedValue({ ...snapshot, operation, related_ids: [], usage: totals.usage }),
    conversations: vi.fn<ActivityApi['conversations']>().mockResolvedValue({ ...page, items: [] }),
    conversation: vi.fn<ActivityApi['conversation']>(),
    collection: vi.fn<ActivityApi['collection']>().mockResolvedValue(collection),
    mcp: vi.fn<ActivityApi['mcp']>().mockResolvedValue({ as_of: snapshot.as_of, summary: usageSummaryFixture(7, count) })
  };
}
