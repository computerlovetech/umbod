import { afterEach, beforeEach, describe, expect, test, vi, type Mock } from 'vitest';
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

function expectScope(active: ActivityScope): void {
  const group = document.querySelector('header [role="group"][aria-label="Activity scope"]');
  expect(group?.querySelectorAll('button')).toHaveLength(2);
  for (const [label, scope] of [['My activity', 'me'], ['All users', 'admin']]) {
    const option = button(label);
    expect(group?.contains(option)).toBe(true);
    expect(option.disabled).toBe(false);
    expect(option.getAttribute('aria-pressed')).toBe(String(scope === active));
  }
}

function expectNoScope(): void {
  expect(document.querySelector('[aria-label="Activity scope"]')).toBeNull();
  expect([...document.querySelectorAll('button')].map((item): string => item.textContent.trim()))
    .not.toContain('All users');
}

function expectInactiveDashboard(): void {
  expectNoScope();
  expect(document.querySelector('[aria-label="Dashboard views"] [aria-current="page"]')?.textContent).toBe('Activity');
  expect(document.querySelector('[aria-label="Time period"]')).toBeNull();
  expect(document.body.textContent).not.toContain('Refresh activity');
  expect(document.querySelector('[aria-label="Activity views"]')).toBeNull();
}

async function openOverview(): Promise<void> {
  const overview = await vi.waitFor(() => button('Overview'));
  overview.click();
}

function mountDashboard(inputs = new DashboardIdentityProps(identity('A'))): {
  personal: ReturnType<typeof dashboardActivityApi>;
  admin: ReturnType<typeof dashboardActivityApi>;
  get: Mock<() => Promise<WorkspaceProfile>>;
} {
  const personal = dashboardActivityApi(1);
  const admin = dashboardActivityApi(9);
  const get = vi.fn<() => Promise<WorkspaceProfile>>().mockResolvedValue(profile('A'));
  component = mountWorkspace(Dashboard, { target: document.body, props: {
    get accountIdentity(): HeaderAccountIdentityState { return inputs.identity; },
    createApi: (scope: ActivityScope): ActivityApi => scope === 'admin' ? admin : personal,
    createWorkspaceApi: () => ({ profile: { get } })
  } }, '/dashboard');
  return { personal, admin, get };
}

async function selectAllUsers(): Promise<void> {
  const allUsers = await vi.waitFor(() => button('All users'));
  allUsers.click();
  await tick();
  expectScope('admin');
}

describe('Dashboard account isolation', () => {
  test('leaving Dashboard while hidden does not suspend account details for other pages', async (): Promise<void> => {
    const access = new WorkspaceAccessState({ profile: { get: async (): Promise<WorkspaceProfile> => profile('A') } });
    await access.load();
    const workspace = new WorkspaceScope(access);
    const admin = dashboardActivityApi(9);
    const dashboard = new DashboardActivityState((scope): ActivityApi => scope === 'admin' ? admin : dashboardActivityApi(1), workspace);
    dashboard.start(true);
    dashboard.observeAccount();
    dashboard.selectScope('admin');
    const signal = admin.mcp.mock.lastCall?.[1];
    dashboard.observeVisibility(false);
    dashboard.dispose();

    expect(signal?.aborted).toBe(true);
    expect(dashboard.scope).toBe('me');
    expect(workspace.personalIdentity).toMatchObject({ kind: 'visible', hiddenValues: { id: 'verified-A' } });
    workspace.dispose();
  });

  test('a member cannot request admin activity even through direct scope selection', async (): Promise<void> => {
    const member = { ...profile('A'), capabilities: { administration: false } };
    const access = new WorkspaceAccessState({ profile: { get: async (): Promise<WorkspaceProfile> => member } });
    await access.load();
    const workspace = new WorkspaceScope(access);
    const createApi = vi.fn<(scope: ActivityScope) => ActivityApi>().mockReturnValue(dashboardActivityApi(1));
    const dashboard = new DashboardActivityState(createApi, workspace);
    dashboard.start(true);
    dashboard.observeAccount();
    dashboard.selectScope('admin');
    expect(createApi.mock.calls).toEqual([['me']]);
    dashboard.dispose();
    workspace.dispose();
  });

  test.each(['B', 'hidden'] as const)('clears activity and aborts both reads when the account changes to %s', async (destination): Promise<void> => {
    const inputs = new DashboardIdentityProps(identity('A'));
    const profileB = Promise.withResolvers<WorkspaceProfile>();
    const pendingOverview = Promise.withResolvers<Report<'summary'>>();
    const pendingDiscovery = Promise.withResolvers<Report<'harnesses'>>();
    const { personal, admin: api, get: getProfile } = mountDashboard(inputs);
    await selectAllUsers();
    getProfile.mockReturnValue(profileB.promise);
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
    profileB.resolve(profile('B'));
    await vi.waitFor(() => expect(personal.mcp).toHaveBeenCalledTimes(2));
    expectScope('me');
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.textContent).toContain('1'));
    expect(document.querySelector('[aria-label="Workspace sidebar"]')?.textContent).toContain('Account B');
  });

  test('replaces all-user reads with personal reads when the same account loses administration', async (): Promise<void> => {
    const { admin, personal, get } = mountDashboard();
    await selectAllUsers();
    get.mockResolvedValueOnce({ ...profile('A'), capabilities: { administration: false } });
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.textContent).toContain('9'));
    const pending = Promise.withResolvers<Report<'summary'>>();
    admin.summary.mockReturnValueOnce(pending.promise);
    button('Refresh activity').click();
    const signal = admin.summary.mock.lastCall?.[1];
    window.dispatchEvent(new Event('focus'));
    await vi.waitFor(() => expect(personal.mcp).toHaveBeenCalledTimes(2));
    expectNoScope();
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.querySelector('dd')?.textContent).toBe('1'));
    expect(signal?.aborted).toBe(true);
    pending.resolve({ ...page, totals: activityTotals(9), items: [] });
    await tick();
    expect(totalsPanel()?.querySelector('dd')?.textContent).toBe('1');
    expect(personal.harnesses).toHaveBeenCalledOnce();
    window.dispatchEvent(new Event('focus'));
    await vi.waitFor(() => expectScope('me'));
    expect(admin.mcp).toHaveBeenCalledOnce();
  });

  test.each(['admin', 'member'])('starts only seven days of personal MCP requests after %s verification', async (role): Promise<void> => {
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
    verified.resolve({ ...profile('B'), capabilities: { administration: role === 'admin' } });
    await vi.waitFor(() => expect(document.querySelector('[aria-label="MCP request outcomes"]')).not.toBeNull());
    expect(createApi.mock.calls).toEqual([['me']]);
    if (role === 'admin') expectScope('me');
    else expectNoScope();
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

  test('switching scope resets the report and period, but pressing the selected scope does not reload', async (): Promise<void> => {
    const { personal, admin } = mountDashboard();
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.querySelector('dd')?.textContent).toBe('1'));
    await selectAllUsers();
    expect(totalsPanel()).toBeNull();
    expect(admin.mcp).toHaveBeenCalledOnce();
    button('All users').click();
    await tick();
    expect(admin.mcp).toHaveBeenCalledOnce();
    button('30 days').click();
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.querySelector('dd')?.textContent).toBe('9'));
    expect(admin.harnesses).toHaveBeenCalledOnce();
    expect(admin.operations).toHaveBeenCalledOnce();
    button('Collection health').click();
    await tick();
    expect(admin.collection).toHaveBeenCalledOnce();
    expect(personal.collection).not.toHaveBeenCalled();
    button('My activity').click();
    await tick();
    expectScope('me');
    expect(button('MCP requests').getAttribute('aria-pressed')).toBe('true');
    expect(button('7 days').getAttribute('aria-pressed')).toBe('true');
    expect(personal.mcp).toHaveBeenCalledTimes(2);
  });

  test('returning to personal activity ignores late overview and discovery results from the previous session', async (): Promise<void> => {
    const { personal } = mountDashboard();
    const overview = Promise.withResolvers<Report<'summary'>>();
    const discovery = Promise.withResolvers<Report<'harnesses'>>();
    personal.summary.mockReturnValueOnce(overview.promise);
    personal.harnesses.mockReturnValueOnce(discovery.promise);
    await openOverview();
    const reportSignal = personal.summary.mock.lastCall?.[1];
    const discoverySignal = personal.harnesses.mock.lastCall?.[1];
    await selectAllUsers();
    expect(reportSignal?.aborted).toBe(true);
    expect(discoverySignal?.aborted).toBe(true);
    button('My activity').click();
    await tick();
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.querySelector('dd')?.textContent).toBe('1'));
    overview.resolve({ ...page, totals: activityTotals(7), items: [] });
    discovery.reject(new HttpError(403, 'Forbidden', null));
    await tick();
    expectScope('me');
    expect(totalsPanel()?.querySelector('dd')?.textContent).toBe('1');
  });

  test.each(['changed account', 'failed verification'])('drops All users after %s with unchanged header identity', async (reason): Promise<void> => {
    const { personal, admin, get } = mountDashboard();
    await selectAllUsers();
    if (reason === 'changed account') get.mockResolvedValueOnce(profile('B'));
    else get.mockRejectedValueOnce(new Error('Unavailable'));
    window.dispatchEvent(new Event('focus'));
    if (reason === 'failed verification') {
      const retry = await vi.waitFor(() => button('Try again'));
      expectInactiveDashboard();
      expect(personal.mcp).toHaveBeenCalledOnce();
      retry.click();
    }
    await vi.waitFor(() => expect(personal.mcp).toHaveBeenCalledTimes(2));
    expectScope('me');
    expect(admin.mcp).toHaveBeenCalledOnce();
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
    const { admin: api, personal } = mountDashboard();
    await selectAllUsers();
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.textContent).toContain('9'));
    api.harnesses.mockRejectedValueOnce(error);
    button('Refresh activity').click();
    const read = api.summary.mock.lastCall?.[1];
    await vi.waitFor(() => expect(document.body.textContent).toContain(message));
    expect(read?.aborted).toBe(true);
    expect(totalsPanel()).toBeNull();
    expectInactiveDashboard();
    expect(personal.mcp).toHaveBeenCalledOnce();
    expect(personal.summary).not.toHaveBeenCalled();
    expect(button(error instanceof AuthenticationRequiredError ? 'Sign in' : 'Try again').disabled).toBe(false);
  });

  test('an earlier verification cannot resume All users while a newer check is pending', async (): Promise<void> => {
    const { get, admin, personal } = mountDashboard();
    await selectAllUsers();
    const first = Promise.withResolvers<WorkspaceProfile>();
    const latest = Promise.withResolvers<WorkspaceProfile>();
    get.mockReturnValueOnce(first.promise).mockReturnValueOnce(latest.promise);
    window.dispatchEvent(new Event('focus'));
    document.dispatchEvent(new Event('visibilitychange'));
    expect(get).toHaveBeenCalledTimes(3);
    first.resolve(profile('A'));
    await tick();
    expectInactiveDashboard();
    expect(admin.mcp).toHaveBeenCalledOnce();
    latest.resolve(profile('B'));
    await vi.waitFor(() => expect(personal.mcp).toHaveBeenCalledTimes(2));
    expectScope('me');
    expect(admin.mcp).toHaveBeenCalledOnce();
  });

  test.each(['focus', 'visibility'] as const)('reverifies on %s and retains view and period for the same account', async (event): Promise<void> => {
    const verified = Promise.withResolvers<WorkspaceProfile>();
    const pending = Promise.withResolvers<Report<'summary'>>();
    const { admin: api, personal, get: getProfile } = mountDashboard();
    await selectAllUsers();
    getProfile.mockReturnValue(verified.promise);
    await openOverview();
    await vi.waitFor(() => expect(totalsPanel()?.textContent).toContain('9'));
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
    expectInactiveDashboard();
    expect(api.summary).toHaveBeenCalledTimes(3);
    pending.resolve({ ...page, totals: activityTotals(1), items: [] });
    verified.resolve(profile('A'));
    await vi.waitFor(() => expect(totalsPanel()?.querySelector('dd')?.textContent).toBe('9'));
    expectScope('admin');
    expect(personal.mcp).toHaveBeenCalledOnce();
    expect(api.summary).toHaveBeenCalledTimes(5);
    expect(button('30 days').getAttribute('aria-pressed')).toBe('true');
  });
});
