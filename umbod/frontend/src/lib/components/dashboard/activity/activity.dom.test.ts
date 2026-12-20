import { afterEach, describe, expect, test, vi } from 'vitest';
import { mount, tick, unmount } from 'svelte';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { ActivityState } from '#lib/dashboard/activity/activity-state.svelte.js';
import { activityTotals, dashboardActivityApi, harness, operation, page, snapshot } from '#lib/dashboard/activity/activity.test-support.js';
import type { Report } from '#lib/dashboard/activity/domain/activity-api.js';
import Activity from './Activity.svelte';

let component: ReturnType<typeof mount> | undefined;
let activity: ActivityState;

afterEach(async (): Promise<void> => {
  activity.dispose();
  if (component) await unmount(component);
  document.body.replaceChildren();
});

async function render(api: ReturnType<typeof dashboardActivityApi>): Promise<void> {
  activity = new ActivityState(api, 'owner', (): string => 'owner');
  component = mount(Activity, { target: document.body, props: { state: activity } });
  await activity.refresh();
  await tick();
}

function button(label: string): HTMLButtonElement {
  const match = [...document.querySelectorAll('button')].find((item): boolean => item.textContent.trim().startsWith(label));
  if (!match) throw new Error('Missing button: ' + label);
  return match;
}

async function renderOverview(api: ReturnType<typeof dashboardActivityApi>): Promise<void> {
  await render(api);
  button('Overview').click();
  await vi.waitFor(() => expect(document.querySelector('[aria-label="Selection totals"]')).not.toBeNull());
}

const totals = activityTotals(3);
const group = { key: 'fourth', label: harness.display_name, filters: { harness: harness.id }, totals };

describe('Dashboard Activity', () => {
  test('filters by harness and variant through the shared dropdowns', async (): Promise<void> => {
    const api = dashboardActivityApi(3);
    await renderOverview(api);

    async function choose(label: string, option: string): Promise<void> {
      const trigger = document.querySelector<HTMLButtonElement>(`button[role="combobox"][aria-label="${label}"]`);
      if (!trigger) throw new Error('Missing dropdown: ' + label);
      trigger.click();
      await tick();
      const item = [...document.querySelectorAll<HTMLElement>('[role="option"]')]
        .find((row): boolean => row.textContent.trim() === option);
      if (!item) throw new Error('Missing option: ' + option);
      item.click();
      await tick();
    }

    await choose('Harness', harness.display_name);
    await choose('Variant', 'CLI');
    expect(api.summary.mock.calls.at(-1)?.[0]).toMatchObject({ harness: harness.id, variant: 'CLI' });
    await choose('Harness', 'All harnesses');
    expect(document.querySelector('[aria-label="Variant"]')).toBeNull();
  });

  test('switches to Overview and completes daily pages before presenting the series', async (): Promise<void> => {
    const api = dashboardActivityApi(3);
    api.summary.mockResolvedValueOnce({ ...page, items: [group], totals })
      .mockResolvedValueOnce({ ...page, totals, items: [{ ...group, key: 'day1', label: 'First day' }], next_cursor: 'more' })
      .mockResolvedValueOnce({ ...page, totals, items: [{ ...group, key: 'day2', label: 'Last day' }] });
    await renderOverview(api);
    expect(api.summary.mock.calls[2][0]).toMatchObject({ snapshot: 's1', limit: 100, group_by: 'day', cursor: 'more' });
    expect(api.operations.mock.calls[0][0]).toMatchObject({ snapshot: 's1' });
    expect(api.mcp).toHaveBeenCalledOnce();
    expect(api.collection).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain('First day');
    expect(document.body.textContent).toContain('Last day');
    expect(document.querySelector('[aria-label="Pricing unavailable"]')).not.toBeNull();
    expect(document.body.textContent).toMatch(/0\s*partial · 1 of 2 observed/);
    button('Fourth harness').click();
    await tick();
    expect(api.summary.mock.calls[3][0]).toMatchObject({ harness: harness.id, snapshot: undefined });
    expect(document.querySelector('[aria-label="Variant"]')).not.toBeNull();
    expect(document.body.innerHTML).not.toContain('invalid.test');
  });

  test('rounds observed duration and omits meaningless sample counts', async (): Promise<void> => {
    const api = dashboardActivityApi(3);
    const measured = activityTotals(3);
    measured.duration_ms = { value: 358.428571, unit: 'ms', coverage: 'partial', samples: { known: 2, eligible: 3 } };
    measured.usage.total_tokens.samples = { known: 0, eligible: 0 };
    api.summary.mockResolvedValue({ ...page, totals: measured, items: [] });
    await renderOverview(api);
    expect(document.body.textContent).toContain('358.4 ms');
    expect(document.body.textContent).toContain('2 of 3 observed');
    expect(document.body.textContent).not.toContain('0 of 0 observed');
  });

  test('keeps live readers independent of failed discovery and projection; retries MCP in isolation', async (): Promise<void> => {
    const api = dashboardActivityApi(1);
    api.harnesses.mockRejectedValue(new Error('private'));
    api.summary.mockRejectedValue(new Error('private'));
    await render(api);
    const attribution = 'Server requests · As of 2026-11-09 12:00:00 UTC';
    expect(document.body.textContent).toContain(attribution);
    button('Overview').click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Retry'));
    api.mcp.mockRejectedValueOnce(new HttpError(503, 'Unavailable', null));
    expect(document.body.textContent).not.toContain(attribution);
    expect(document.body.textContent).not.toContain('All harnesses');
    expect(document.body.textContent).not.toContain('private');
    button('MCP requests').click();
    await tick();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Retry'));
    expect(document.body.textContent).not.toContain(attribution);
    button('Retry').click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('7 calls'));
    expect(document.body.textContent).toContain(attribution);
    button('Collection health').click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('No signals received'));
    expect(api.mcp.mock.lastCall?.[0]).toEqual(activity.selection.window);
    expect(api.collection.mock.calls[0][0]).toEqual(activity.selection.window);
    expect(api.harnesses).toHaveBeenCalledTimes(1);
  });

  test.each([
    { mode: 'logs_only', age: 'Not enabled', status: 'archived' },
    { mode: 'all_signals', age: '22 d 18 h', status: 'pending' }
  ] as const)('reports receipt processing for $mode', async ({ mode, age, status }): Promise<void> => {
    const api = dashboardActivityApi(0);
    api.collection.mockResolvedValue({
      as_of: snapshot.as_of, window: page.window, archive_mode: mode, coverage: 'partial',
      dispositions: 'unavailable', gaps: 'unavailable', harness_attribution: 'unavailable',
      last_receipt_at: page.as_of, oldest_pending_age_seconds: 1965941.457533,
      receipts: [{ signal: 'logs', state: 'pending', count: 7, first_receipt_at: page.window.start, last_receipt_at: page.as_of }]
    });
    await render(api);
    button('Collection health').click();
    await vi.waitFor(() => expect(document.body.textContent).toContain(age));
    expect(document.body.textContent).toContain('Logs · ' + status);
    expect(document.body.textContent).not.toContain('1965941');
  });

  test('discards late results and starts a fresh snapshot after expiry', async (): Promise<void> => {
    const api = dashboardActivityApi(1);
    await render(api);
    const late = Promise.withResolvers<Report<'summary'>>();
    api.summary.mockReturnValueOnce(late.promise);
    button('Agents').click();
    expect(api.summary.mock.lastCall?.[0].operation).toBe('invoke_agent');
    api.summary.mockRejectedValueOnce(new HttpError(410, 'Expired', null));
    button('Tools').click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Snapshot expired'));
    expect(api.operations.mock.lastCall?.[0].operation).toBe('execute_tool');
    late.resolve({ ...page, totals, items: [{ ...group, label: 'Stale agent' }] });
    await tick();
    expect(document.body.textContent).not.toContain('Stale agent');
  });

  test('restarts each expired snapshot on later drill-downs', async (): Promise<void> => {
    const api = dashboardActivityApi(1);
    api.operations.mockResolvedValue({ ...page, items: [operation] });
    await renderOverview(api);
    for (let attempt = 0; attempt < 2; attempt++) {
      const previous = api.operations.mock.calls.length;
      api.operation.mockRejectedValueOnce(new HttpError(410, 'Expired', null));
      button('Execute tool').click();
      await vi.waitFor(() => expect(api.operations.mock.calls.length).toBeGreaterThan(previous));
      await tick();
      expect(document.body.textContent).toContain('Snapshot expired');
    }
  });

  test('opens ungrouped operations and follows related events outside execution filters', async (): Promise<void> => {
    const api = dashboardActivityApi(1);
    api.operations.mockResolvedValue({ ...page, items: [operation] });
    api.operation.mockResolvedValueOnce({ ...snapshot, operation, related_ids: ['permission'], usage: totals.usage });
    await renderOverview(api);
    button('Execute tool').click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Related event'));
    button('Related event').click();
    expect(api.operation.mock.lastCall?.[0]).toEqual({ id: 'permission', snapshot: 's1' });
    expect(api.conversations).not.toHaveBeenCalled();
  });

  test('keeps search and list while opening a filtered chronological timeline', async (): Promise<void> => {
    const api = dashboardActivityApi(1);
    const conversation = {
      id: 'c1', display_reference: 'Reference one', harness, variant: 'CLI',
      first_seen_at: page.window.start, last_seen_at: page.as_of, totals
    };
    api.conversations.mockResolvedValue({ ...page, items: [conversation] });
    api.conversation.mockResolvedValue({ ...snapshot, window: page.window, conversation });
    await render(api);
    button('Conversations').click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Reference one'));
    const search = document.querySelector<HTMLInputElement>('input[type=search]')!;
    search.value = 'Ref';
    button('Search').click();
    await vi.waitFor(() => expect(api.conversations.mock.lastCall?.[0].q).toBe('Ref'));
    await vi.waitFor(() => expect(button('Reference one')).toBeDefined());
    const trigger = button('Reference one');
    trigger.focus();
    trigger.click();
    await vi.waitFor(() => expect(api.operations.mock.lastCall?.[0]).toMatchObject({ conversation_id: 'c1', order: 'asc', snapshot: 's1' }));
    button('Back').click();
    await tick();
    expect(search.value).toBe('Ref');
    expect(document.querySelector('dialog')).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });
});
