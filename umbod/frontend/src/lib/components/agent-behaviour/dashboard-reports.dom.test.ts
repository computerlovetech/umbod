import { afterEach, beforeEach, expect, test, vi, type Mock } from 'vitest';
import { tick, unmount } from 'svelte';
import { SvelteURL } from 'svelte/reactivity';
import { mountWorkspace } from '#lib/components/workspace/mount-workspace.test-support.js';
import { InMemoryAgentBehaviourApi, storedReport } from '#lib/agent-behaviour/in-memory.test-support.js';
import * as adminClient from '#lib/agent-behaviour/infrastructure/api.js';
import * as personalClient from '#lib/agent-behaviour/infrastructure/personal-api.js';
import type { WorkspaceProfile } from '#lib/workspace/domain/profile.js';
import DashboardReports from './DashboardReports.svelte';

let component: ReturnType<typeof mountWorkspace> | undefined;
const path = '/dashboard/agent-behaviour';

beforeEach((): void => {
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
});

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  vi.restoreAllMocks();
});

function openReports(url: SvelteURL, administration: boolean, initial?: Promise<WorkspaceProfile>): {
  admin: InMemoryAgentBehaviourApi;
  personal: InMemoryAgentBehaviourApi;
  profile: WorkspaceProfile;
  getProfile: Mock<() => Promise<WorkspaceProfile>>;
} {
  const admin = new InMemoryAgentBehaviourApi();
  const personal = new InMemoryAgentBehaviourApi();
  vi.spyOn(adminClient, 'agentBehaviourApi').mockReturnValue(admin);
  vi.spyOn(personalClient, 'personalAgentBehaviourApi').mockReturnValue(personal);
  const profile = {
    identity_key: 'verified', user: { id: 'member', name: 'Member', email: null, picture: null },
    capabilities: { administration }
  };
  const getProfile = vi.fn<() => Promise<WorkspaceProfile>>().mockResolvedValue(profile);
  if (initial) getProfile.mockReturnValueOnce(initial);
  component = mountWorkspace(DashboardReports, { target: document.body, props: {
    get reportId(): string | null { return url.searchParams.get('report'); },
    createWorkspaceApi: () => ({ profile: { get: getProfile } })
  } }, path);
  return { admin, personal, profile, getProfile };
}

test.each([true, false])('report bookmarks and list navigation respect administration %s', async (administration): Promise<void> => {
  const report = storedReport();
  const url = new SvelteURL(`https://umbod.test${path}?report=${report.report_id}`);
  const { admin, personal } = openReports(url, administration);
  const api = administration ? admin : personal;
  api.rows = [report];
  await vi.waitFor(() => expect(document.querySelector('#report-heading')?.textContent).toBe('Historical review'));
  expect(document.querySelector('nav[aria-label="Dashboard views"] [aria-current="page"]')?.textContent).toBe('Agent behaviour');
  expect(document.querySelector('nav[aria-label="Dashboard views"] a[href="/dashboard"]')?.textContent).toBe('Activity');
  expect(document.body.textContent?.includes('Delete entry')).toBe(administration);
  expect(document.querySelector('a.admin-back-link')?.getAttribute('href')).toBe(path);
  url.search = '';
  await vi.waitFor(() => expect(document.querySelector('a.report-row')?.getAttribute('href')).toBe(`${path}?report=${report.report_id}`));
  expect(document.querySelector('#report-heading')).toBeNull();
  expect(document.querySelector('[aria-label="Activity views"]')).toBeNull();
  expect(Boolean(document.querySelector('.collection-notice'))).toBe(administration);
  url.searchParams.set('report', report.report_id);
  await vi.waitFor(() => expect(document.querySelector('#report-heading')?.textContent).toBe('Historical review'));
});

test('resumes when the tab returns before the initial profile resolves', async (): Promise<void> => {
  const initial = Promise.withResolvers<WorkspaceProfile>();
  const { personal, profile, getProfile } = openReports(new SvelteURL(`https://umbod.test${path}`), false, initial.promise);
  personal.rows = [storedReport()];
  await vi.waitFor(() => expect(getProfile).toHaveBeenCalledOnce());
  for (const visibility of ['hidden', 'visible'] as const) {
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue(visibility);
    document.dispatchEvent(new Event('visibilitychange'));
    await tick();
  }
  initial.resolve(profile);
  await vi.waitFor(() => expect(document.querySelector('.report-row')).not.toBeNull());
  expect(document.body.textContent).not.toContain('Loading reports');
});

function click(selector: string, label: string): void {
  const control = [...document.querySelectorAll<HTMLElement>(selector)].find((item): boolean => item.textContent?.trim() === label);
  if (!control) throw new Error(`Missing ${label}`);
  control.click();
}

test.each(['account', 'role'])('focus restores the filtered page only until the %s changes', async (change): Promise<void> => {
  const { admin, personal, profile, getProfile } = openReports(new SvelteURL(`https://umbod.test${path}`), true);
  admin.rows = Array.from({ length: 26 }, (_, index) => ({ ...storedReport(), report_id: `00000000-0000-4000-8000-${String(index).padStart(12, '0')}` }));
  const list = vi.spyOn(admin.reports, 'list');
  const personalList = vi.spyOn(personal.reports, 'list');
  await vi.waitFor(() => expect(document.querySelector('.report-row')).not.toBeNull());
  click('.query-toggle', 'Edit query');
  await tick();
  click('[role="combobox"] span', 'All statuses');
  await tick();
  click('[role="option"]', 'Observed');
  await tick();
  click('button', 'Run query');
  await tick();
  await vi.waitFor(() => expect(document.querySelectorAll('.report-row')).toHaveLength(25));
  expect(list.mock.lastCall?.[0].status).toBe('observed');
  click('button', 'Next');
  await vi.waitFor(() => expect(document.body.textContent).toContain('Page 2'));

  const recheck = Promise.withResolvers<WorkspaceProfile>();
  getProfile.mockReturnValueOnce(recheck.promise);
  window.dispatchEvent(new Event('focus'));
  await tick();
  expect(document.querySelector('.report-row')).toBeNull();
  admin.rows = [];
  recheck.resolve(profile);
  await vi.waitFor(() => expect(document.body.textContent).toContain('No entries match this query.'));
  expect(list.mock.lastCall?.[0]).toMatchObject({ status: 'observed', offset: 25 });
  expect(document.body.textContent).toContain('Page 2');

  if (change === 'role') profile.capabilities.administration = false;
  else profile.identity_key = 'another-member';
  window.dispatchEvent(new Event('focus'));
  await vi.waitFor(() => expect(document.body.textContent).toContain('Page 1'));
  expect((change === 'role' ? personalList : list).mock.lastCall?.[0]).toEqual({ limit: 25, offset: 0 });
});

test('a late administrator detail cannot populate a now inaccessible personal bookmark', async (): Promise<void> => {
  const report = storedReport();
  const { admin, profile } = openReports(new SvelteURL(`https://umbod.test${path}?report=${report.report_id}`), true);
  const pending = Promise.withResolvers<typeof report>();
  const get = vi.spyOn(admin.reports, 'get').mockReturnValue(pending.promise);
  await vi.waitFor(() => expect(get).toHaveBeenCalledOnce());
  profile.capabilities.administration = false;
  window.dispatchEvent(new Event('focus'));
  await vi.waitFor(() => expect(document.body.textContent).toContain('This entry is no longer available.'));
  expect(get.mock.lastCall?.[1]?.aborted).toBe(true);
  pending.resolve(report);
  await tick();
  expect(document.body.textContent).not.toContain('Historical review');
  expect(document.body.textContent).not.toContain('Delete entry');
});
