import { describe, expect, test, vi } from 'vitest';
import { InMemoryPublicConfigurationProvider } from '#lib/admin/infrastructure/public-configuration.js';
import { browserTransport, type TransportRequest } from '#lib/admin/infrastructure/transport.js';
import { usageSummaryFixture } from '#lib/dashboard/usage-fixtures.test-support.js';
import { activityTotals, harness, operation, page, snapshot } from '../activity.test-support.js';
import { createActivityApi } from './activity-api.js';

const period = { from: page.window.start, to: page.window.end };
const signal = new AbortController().signal;
const totals = activityTotals(1);

describe('Activity HTTP contract', () => {
  test.each(['me', 'admin'] as const)('uses scoped %s GET queries, escaped IDs and explicit continuations', async (scope): Promise<void> => {
    const calls: TransportRequest<unknown>[] = [];
    const api = createActivityApi({
      request<T>(request: TransportRequest<T>): Promise<T> {
        calls.push(request);
        return Promise.reject(new Error('Recorded'));
      }
    }, scope);
    await Promise.allSettled([
      api.harnesses({}, signal), api.summary({ ...period, group_by: 'day', limit: 100 }, signal),
      api.operations({ ...period, order: 'asc', cursor: 'a+b', snapshot: 's1', conversation_id: 'c1' }, signal),
      api.operation({ id: 'a#b', snapshot: 's1' }, signal),
      api.conversations({ ...period, q: 'a & b' }, signal), api.conversation({ ...period, id: 'c1' }, signal),
      api.collection(period, signal), api.mcp(period, signal)
    ]);
    const range = new URLSearchParams(period).toString();
    expect(calls.map((call): string => call.path)).toEqual([
      `/${scope}/activity/harnesses`, `/${scope}/activity/summary?` + range + '&limit=100&group_by=day',
      `/${scope}/activity/operations?` + range + '&conversation_id=c1&snapshot=s1&cursor=a%2Bb&order=asc',
      `/${scope}/activity/operations/a%23b?snapshot=s1`, `/${scope}/activity/conversations?` + range + '&q=a+%26+b',
      `/${scope}/activity/conversations/c1?` + range, `/${scope}/activity/collection?` + range, `/${scope}/activity/mcp/summary?` + range
    ]);
    for (const call of calls) {
      expect(call).toMatchObject({ method: 'GET', signal });
      expect(call.outputSchema).toBeDefined();
      expect(call.body).toBeUndefined();
    }
  });

  test('blocks invalid filters, continuation, range and hidden parameters before transport', async (): Promise<void> => {
    const request = vi.fn();
    const api = createActivityApi({ request }, 'me');
    const extra = { ...period, harness: 'fourth' };
    for (const result of await Promise.allSettled([
      api.summary({ ...period, variant: 'CLI' }, signal), api.operations({ ...period, model: 'm' }, signal),
      api.conversations({ ...period, q: 'a'.repeat(129) }, signal), api.operations({ ...period, cursor: 'c' }, signal),
      api.mcp({ from: 'invalid', to: period.to }, signal),
      api.mcp({ from: '2025-01-01T00:00:00Z', to: '2025-04-01T00:00:00.000001Z' }, signal),
      api.operation({ id: '..' }, signal), api.mcp(extra, signal), api.collection(extra, signal),
      api.summary({ ...period, from: '2025-01-01T00:00:00Z' }, signal)
    ])) expect(result).toMatchObject({ status: 'rejected', reason: { direction: 'outbound' } });
    expect(request).not.toHaveBeenCalled();
  });

  test.each([
    ['2025-01-01T00:00:00Z', '2025-04-01T00:00:00Z', '2025-04-01', 90],
    ['2025-01-01T12:00:00Z', '2025-04-01T12:00:00Z', '2025-04-02', 91],
    ['2024-12-31T23:30:00-01:00', '2025-01-02T02:00:00+02:00', '2025-01-02', 1],
    ['2025-01-01T12:00:00Z', '2025-01-01T13:00:00Z', '2025-01-02', 1],
    ['2025-01-01T12:00:00Z', '2025-01-02T00:00:00.000001Z', '2025-01-03', 2]
  ])('matches historical MCP dates for %s to %s', async (from, to, end, length): Promise<void> => {
    const summary = usageSummaryFixture();
    const daily = Array.from({ length }, (_, i) => ({
      date: new Date(Date.UTC(2025, 0, i + 1)).toISOString().slice(0, 10), counts: summary.daily[0].counts
    }));
    const range = { start: '2025-01-01', end, timezone: 'UTC' };
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json({
      as_of: snapshot.as_of, summary: { ...summary, daily, range }
    }));
    const api = createActivityApi(browserTransport({
      fetch, configuration: new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: 'https://mcp.example.test' })
    }), 'me');
    const result = await api.mcp({ from, to }, signal);
    expect(result.summary.daily).toHaveLength(length);
  });

  test('accepts open identities and measured zero, rejects raw details, wrong snapshots and windows', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    const api = createActivityApi(browserTransport({
      fetch, configuration: new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: 'https://mcp.example.test' })
    }), 'me');
    fetch.mockResolvedValueOnce(Response.json({ ...snapshot, items: [harness] }));
    expect((await api.harnesses({}, signal)).items[0]).toEqual(harness);
    const detail = { ...snapshot, operation, usage: totals.usage, related_ids: [] };
    fetch.mockResolvedValueOnce(Response.json(detail));
    expect((await api.operation({ id: operation.id }, signal)).usage.input_tokens.value).toBe(0);
    fetch.mockResolvedValueOnce(Response.json({ ...detail, operation: { ...operation, prompt: 'hidden' } }));
    await expect(api.operation({ id: operation.id }, signal)).rejects.toMatchObject({ direction: 'inbound' });
    fetch.mockResolvedValueOnce(Response.json({ ...page, totals, items: [] }));
    await expect(api.summary({ ...period, snapshot: 'other' }, signal)).rejects.toMatchObject({ direction: 'inbound' });
    fetch.mockResolvedValueOnce(Response.json({ ...page, items: [] }));
    await expect(api.operations({ ...period, from: '2026-11-02T00:00:00Z' }, signal)).rejects.toMatchObject({ direction: 'inbound' });
    fetch.mockResolvedValueOnce(Response.json({ as_of: snapshot.as_of, summary: usageSummaryFixture() }));
    expect((await api.mcp(period, signal)).summary.daily).toHaveLength(7);
    fetch.mockResolvedValueOnce(Response.json({ as_of: snapshot.as_of, summary: usageSummaryFixture() }));
    await expect(api.mcp({ ...period, to: '2026-11-10T01:00:00Z' }, signal)).rejects.toMatchObject({ direction: 'inbound' });
    fetch.mockResolvedValueOnce(Response.json({ as_of: period.to, summary: usageSummaryFixture() }));
    await expect(api.mcp(period, signal)).rejects.toMatchObject({ direction: 'inbound' });
  });
});
