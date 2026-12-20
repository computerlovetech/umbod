import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { mountWorkspace } from '#lib/components/workspace/mount-workspace.test-support.js';
import { tick, unmount } from 'svelte';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { HeaderAccountIdentityState } from '#lib/header/accountIdentity.js';
import { page, snapshot, activityTotals, dashboardActivityApi } from '#lib/dashboard/activity/activity.test-support.js';
import type { ActivityApi, ActivityScope, Report } from '#lib/dashboard/activity/domain/activity-api.js';
import { DashboardActivityState } from '#lib/dashboard/state/dashboard-activity-state.svelte.js';
import { WorkspaceAccessState } from '#lib/workspace/workspace-access-state.svelte.js';
import { WorkspaceScope } from '#lib/workspace/workspace-scope.svelte.js';
import type { WorkspaceProfile } from '#lib/workspace/domain/profile.js';
import { DashboardIdentityProps } from './identity-props.test-support.svelte';
import Dashboard from './Dashboard.svelte';

let component: ReturnType<typeof mountWorkspace> | undefined;

beforeEach((): void => {
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
});

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  vi.restoreAllMocks();
});

function identity(id: string): HeaderAccountIdentityState {
  return { kind: 'visible', name: `Account ${id}`, email: null, picture: null, hiddenValues: { id: `header-${id}` } };
}

function profile(id: string): WorkspaceProfile {
  return { identity_key: `verified-${id}`, user: { id: `header-${id}`, name: `Account ${id}`, email: null, picture: null }, capabilities: { administration: true } };
}

function totalsPanel(): Element | null { return document.querySelector('[aria-label="Selection totals"]'); }

function button(label: string): HTMLButtonElement {
  const match = [...document.querySelectorAll('button')].find((item): boolean => item.textContent?.trim() === label);
  if (!match) throw new Error(`Button not found: ${label}`);
  return match;
}

function expectInactiveDashboard(): void {
  expect(document.querySelector('[aria-label="Dashboard views"] [aria-current="page"]')?.textContent).toBe('Activity');
  expect(document.querySelector('[aria-label="Time period"]')).toBeNull();
  expect(document.body.textContent).not.toContain('Refresh activity');
  expect(document.querySelector('[aria-label="Activity views"]')).toBeNull();
}

async function openOverview(): Promise<void> {
  const overview = await vi.waitFor(() => button('Overview'));
  overview.click();
}

describe('Dashboard account isolation', () => {
  test('leaving Dashboard while hidden does not suspend account details for other pages', async (): Promise<void> => {
    const access = new WorkspaceAccessState({ profile: { get: async (): Promise<WorkspaceProfile> => profile('A') } });
    await access.load();
    const workspace = new WorkspaceScope(access);
    const dashboard = new DashboardActivityState(() => dashboardActivityApi(1), workspace);
    dashboard.start(true);
    dashboard.observeVisibility(false);
    dashboard.dispose();

    expect(workspace.personalIdentity).toMatchObject({ kind: 'visible', hiddenValues: { id: 'verified-A' } });
    workspace.dispose();
  });

  test.each(['B', 'hidden'] as const)('clears activity and aborts both reads when the account changes to %s', async (destination): Promise<void> => {
    const inputs = new DashboardIdentityProps(identity('A'));
    const profileB = Promise.withResolvers<WorkspaceProfile>();
    const pendingOverview = Promise.withResolvers<Report<'summary'>>();
    const pendingDiscovery = Promise.withResolvers<Report<'harnesses'>>();
    const api = dashboardActivityApi(9);
    const getProfile = vi.fn<() => Promise<WorkspaceProfile>>().mockResolvedValueOnce(profile('A')).mockReturnValue(profileB.promise);
    component = mountWorkspace(Dashboard, { target: document.body, props: {
      get accountIdentity(): HeaderAccountIdentityState { return inputs.identity; },
      createApi: () => api,
      createWorkspaceApi: () => ({ profile: { get: getProfile } })
    } }, '/dashboard');
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.textContent).toContain('9'));
    api.summary.mockReturnValueOnce(pendingOverview.promise);
    api.harnesses.mockReturnValueOnce(pendingDiscovery.promise);
    await tick();
    button('Refresh activity').click();
    const overviewSignal = api.summary.mock.lastCall?.[1];
    const discoverySignal = api.harnesses.mock.lastCall?.[1];
    inputs.replace(destination === 'B' ? identity('B') : { kind: 'hidden' });
    await tick();
    expect(overviewSignal?.aborted).toBe(true);
    expect(discoverySignal?.aborted).toBe(true);
    expect(totalsPanel()).toBeNull();
    expect(document.querySelector('[aria-label="Activity views"]')).toBeNull();
    pendingOverview.resolve({ ...page, totals: activityTotals(9), items: [] });
    pendingDiscovery.resolve({ ...snapshot, items: [] });
    await tick();
    expect(totalsPanel()).toBeNull();
    expect(api.summary).toHaveBeenCalledTimes(3);
    if (destination === 'hidden') {
      expect(getProfile).toHaveBeenCalledTimes(1);
      return;
    }
    expect(getProfile).toHaveBeenCalledTimes(2);
    api.summary.mockResolvedValue({ ...page, totals: activityTotals(1), items: [] });
    profileB.resolve(profile('B'));
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.textContent).toContain('1'));
    expect(document.querySelector('[aria-label="Workspace sidebar"]')?.textContent).toContain('Account B');
  });

  test('replaces all-user reads with personal reads when the same account loses administration', async (): Promise<void> => {
    const admin = dashboardActivityApi(9);
    const personal = dashboardActivityApi(1);
    const member = { ...profile('A'), capabilities: { administration: false } };
    const get = vi.fn<() => Promise<WorkspaceProfile>>().mockResolvedValueOnce(profile('A')).mockResolvedValue(member);
    component = mountWorkspace(Dashboard, { target: document.body, props: {
      createApi: (scope: ActivityScope): ActivityApi => scope === 'admin' ? admin : personal,
      createWorkspaceApi: () => ({ profile: { get } })
    } }, '/dashboard');
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.textContent).toContain('9'));
    const pending = Promise.withResolvers<Report<'summary'>>();
    admin.summary.mockReturnValueOnce(pending.promise);
    button('Refresh activity').click();
    const signal = admin.summary.mock.lastCall?.[1];
    window.dispatchEvent(new Event('focus'));
    await vi.waitFor(() => expect(personal.mcp).toHaveBeenCalledOnce());
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.querySelector('dd')?.textContent).toBe('1'));
    expect(signal?.aborted).toBe(true);
    pending.resolve({ ...page, totals: activityTotals(9), items: [] });
    await tick();
    expect(totalsPanel()?.querySelector('dd')?.textContent).toBe('1');
    expect(personal.harnesses).toHaveBeenCalledOnce();
  });

  test.each(['admin', 'me'] as const)('starts only seven days of MCP requests after %s verification', async (scope): Promise<void> => {
    const verified = Promise.withResolvers<WorkspaceProfile>();
    const api = dashboardActivityApi(1);
    const createApi = vi.fn<(scope: ActivityScope) => ActivityApi>().mockReturnValue(api);
    const getProfile = vi.fn<() => Promise<WorkspaceProfile>>().mockReturnValue(verified.promise);
    component = mountWorkspace(Dashboard, { target: document.body, props: {
      accountIdentity: identity('A'), createApi,
      createWorkspaceApi: () => ({ profile: { get: getProfile } })
    } }, '/dashboard');
    await vi.waitFor(() => expect(getProfile).toHaveBeenCalledTimes(1));
    expect(createApi).not.toHaveBeenCalled();
    expectInactiveDashboard();
    verified.resolve({ ...profile('B'), capabilities: { administration: scope === 'admin' } });
    await vi.waitFor(() => expect(document.querySelector('[aria-label="MCP request outcomes"]')).not.toBeNull());
    expect(createApi).toHaveBeenCalledWith(scope);
    const header = document.querySelector('h1')?.closest('header');
    expect(header?.querySelector('[aria-label="Dashboard views"]')).toBeTruthy();
    expect(header?.contains(button('7 days'))).toBe(true);
    expect(header?.contains(button('Refresh activity'))).toBe(true);
    expect(document.querySelector('section[aria-label="Activity"] > h2')).toBeNull();
    const tabs = [...document.querySelectorAll('[aria-label="Activity views"] button')];
    expect(tabs.map((tab): string => tab.textContent.trim())).toEqual([
      'MCP requests', 'Overview', 'Conversations', 'Agents', 'Models', 'Tools', 'Usage & cost', 'Collection health'
    ]);
    expect(tabs.filter((tab): boolean => tab.getAttribute('aria-pressed') === 'true')).toEqual([tabs[0]]);
    expect(button('7 days').getAttribute('aria-pressed')).toBe('true');
    const { mcp, ...otherReads } = api;
    expect(mcp).toHaveBeenCalledOnce();
    const [{ from, to }] = mcp.mock.calls[0];
    expect(Date.parse(to) - Date.parse(from)).toBe(7 * 86400000);
    for (const read of Object.values(otherReads)) expect(read).not.toHaveBeenCalled();
  });

  test('keeps the applied window until valid custom dates are submitted from the dashboard', async (): Promise<void> => {
    const api = dashboardActivityApi(1);
    component = mountWorkspace(Dashboard, { target: document.body, props: {
      createApi: () => api,
      createWorkspaceApi: () => ({ profile: { get: (): Promise<WorkspaceProfile> => Promise.resolve(profile('A')) } })
    } }, '/dashboard');
    const custom = await vi.waitFor(() => button('Custom'));
    expect(document.querySelector('input[type="date"]')).toBeNull();
    custom.click();
    await tick();
    expect(custom.getAttribute('aria-expanded')).toBe('true');
    const from = document.querySelector<HTMLInputElement>('input[name="from"]');
    const to = document.querySelector<HTMLInputElement>('input[name="to"]');
    if (!from || !to) throw new Error('Missing custom period fields');
    const original = from.value + ' to ' + to.value + ' (exclusive) · UTC';
    from.value = '2026-02-01';
    to.value = '2026-01-01';
    button('Apply').click();
    await tick();
    expect(document.body.textContent).toContain('Choose a period of 1–90 days.');
    expect(document.body.textContent).toContain(original);
    expect(api.mcp).toHaveBeenCalledOnce();
    to.value = '2026-02-03';
    button('Apply').click();
    await tick();
    expect(custom.getAttribute('aria-pressed')).toBe('true');
    expect(custom.getAttribute('aria-expanded')).toBe('false');
    expect(document.querySelector('input[type="date"]')).toBeNull();
    expect(document.body.textContent).toContain('2026-02-01 to 2026-02-03 (exclusive) · UTC');
    expect(api.mcp.mock.lastCall?.[0]).toEqual({ from: '2026-02-01T00:00:00.000Z', to: '2026-02-03T00:00:00.000Z' });
  });

  test.each([
    { status: 'sign-in', error: new AuthenticationRequiredError(), message: 'Sign in to view your activity.' },
    { status: 'forbidden', error: new HttpError(403, 'Forbidden', null), message: 'Access to activity is unavailable.' }
  ])('clears visible activity on $status from discovery', async ({ error, message }): Promise<void> => {
    const api = dashboardActivityApi(1);
    component = mountWorkspace(Dashboard, { target: document.body, props: {
      accountIdentity: identity('A'), createApi: () => api,
      createWorkspaceApi: () => ({ profile: { get: async (): Promise<WorkspaceProfile> => profile('A') } })
    } }, '/dashboard');
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.textContent).toContain('1'));
    api.harnesses.mockRejectedValueOnce(error);
    button('Refresh activity').click();
    const read = api.summary.mock.lastCall?.[1];
    await vi.waitFor(() => expect(document.body.textContent).toContain(message));
    expect(read?.aborted).toBe(true);
    expect(totalsPanel()).toBeNull();
    expectInactiveDashboard();
  });

  test.each(['focus', 'visibility'] as const)('reverifies on %s and retains view and period for the same account', async (event): Promise<void> => {
    const verified = Promise.withResolvers<WorkspaceProfile>();
    const pending = Promise.withResolvers<Report<'summary'>>();
    const api = dashboardActivityApi(1);
    const getProfile = vi.fn<() => Promise<WorkspaceProfile>>().mockResolvedValueOnce(profile('A')).mockReturnValue(verified.promise);
    component = mountWorkspace(Dashboard, { target: document.body, props: {
      accountIdentity: identity('A'), createApi: () => api,
      createWorkspaceApi: () => ({ profile: { get: getProfile } })
    } }, '/dashboard');
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.textContent).toContain('1'));
    api.summary.mockReturnValueOnce(pending.promise);
    button('30 days').click();
    const pendingSignal = api.summary.mock.lastCall?.[1];
    if (event === 'focus') window.dispatchEvent(new Event('focus'));
    else {
      vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
      document.dispatchEvent(new Event('visibilitychange'));
      await tick();
      expect(getProfile).toHaveBeenCalledTimes(1);
      expect(document.querySelector('[aria-label="Activity views"]')).toBeNull();
      vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
      document.dispatchEvent(new Event('visibilitychange'));
    }
    await vi.waitFor(() => expect(getProfile).toHaveBeenCalledTimes(2));
    expect(pendingSignal?.aborted).toBe(true);
    expect(document.querySelector('[aria-label="Activity views"]')).toBeNull();
    expect(api.summary).toHaveBeenCalledTimes(3);
    pending.resolve({ ...page, totals: activityTotals(9), items: [] });
    verified.resolve(profile('A'));
    await vi.waitFor(() => expect(totalsPanel()?.textContent).toContain('1'));
    expect(api.summary).toHaveBeenCalledTimes(5);
    expect(button('30 days').getAttribute('aria-pressed')).toBe('true');
    expect(totalsPanel()?.textContent).not.toContain('Operations9');

  });
});
