import type { beforeNavigate as registerBeforeNavigate } from '$app/navigation';
import { afterEach, expect, test, vi } from 'vitest';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import { flushSync, mount, unmount } from 'svelte';
import { InMemoryAgentBehaviourApi } from '#lib/agent-behaviour/in-memory.test-support.js';
import AgentDiagnostics from './AgentDiagnostics.svelte';
import type { Configuration } from '#lib/agent-behaviour/domain/schemas.js';

function configuration(): Configuration {
  return { revision: 1, reporting_enabled: true, patterns: [{ id: 'missing-context', name: 'Missing context', description: 'Required context is unavailable.', assessment_prompt: 'Assess unavailable context.', inclusion_criteria: '', exclusion_criteria: '', categories: [], polarity: 'negative', enabled: true }], playbooks: [{ id: 'diagnostics', name: 'Diagnostic reporting', collection_instructions: 'Report factual evidence only.', pattern_ids: ['missing-context'], enabled: true }] };
}

type BeforeNavigate = Parameters<Parameters<typeof registerBeforeNavigate>[0]>[0];

const { beforeNavigate } = vi.hoisted(() => ({ beforeNavigate: vi.fn<typeof registerBeforeNavigate>() }));
vi.mock('$app/navigation', () => ({ beforeNavigate }));
let component: ReturnType<typeof mount> | undefined;
afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  beforeNavigate.mockClear();
});

function required<T extends Element>(selector: string): T {
  const found = document.querySelector<T>(selector);
  expect(found).not.toBeNull();
  return found!;
}

const diagnostics = '/admin/agent-diagnostics';
const reporting = '/admin/system-settings?section=agent-diagnostics';
const findings = '/dashboard/agent-behaviour';
const patternToggle = 'input[type="checkbox"][aria-label="Enable Missing context"]';

function mountDiagnostics(api: InMemoryAgentBehaviourApi): void {
  component = mount(AgentDiagnostics, { target: document.body, props: { api: api.configuration } });
}

test('standalone diagnostics saves pattern changes without querying reports', async (): Promise<void> => {
  const api = new InMemoryAgentBehaviourApi();
  api.current = configuration();
  const list = vi.spyOn(api.reports, 'list');
  mountDiagnostics(api);
  await afterPendingUpdates((): void => expect(document.querySelector(patternToggle)).not.toBeNull());
  expect(required('h1').textContent).toBe('Agent diagnostics');
  expect(required(`a[href="${findings}"]`).textContent).toContain('View findings');
  expect(required(`a[href="${reporting}"]`).textContent).toBe('Reporting settings');
  required<HTMLInputElement>(patternToggle).click();
  flushSync();
  const save = [...document.querySelectorAll<HTMLButtonElement>('.subpage-container button')].find((button): boolean => button.textContent === 'Save changes');
  if (!save) throw new Error('Missing Save changes button');
  expect(save.disabled).toBe(false);
  save.click();
  await afterPendingUpdates((): void => expect(document.body.textContent).toContain('Changes saved'));
  expect(api.current.patterns[0].enabled).toBe(false);
  expect(api.current.reporting_enabled).toBe(true);
  expect(list).not.toHaveBeenCalled();
});

function navigation(path: string | null, type: 'link' | 'popstate' | 'leave'): BeforeNavigate {
  const target = (destination: string): NonNullable<BeforeNavigate['to']> => {
    const url = new URL(destination, 'http://localhost');
    const routeIds: Record<string, NonNullable<BeforeNavigate['to']>['route']['id']> = {
      [diagnostics]: '/admin/agent-diagnostics',
      [findings]: '/(workspace)/dashboard/agent-behaviour',
      '/admin/system-settings': '/admin/system-settings'
    };
    return { params: {}, route: { id: routeIds[url.pathname] ?? null }, url, scroll: null };
  };
  const details = { from: target(diagnostics), to: path ? target(path) : null, willUnload: !path, shallow: false, complete: Promise.resolve(), cancel: vi.fn() };
  if (type === 'link') return { ...details, type, event: new PointerEvent('click') };
  if (type === 'popstate') return { ...details, type, delta: -1, event: new PopStateEvent('popstate') };
  return { ...details, type };
}

test('guards unsaved pattern drafts only when leaving standalone diagnostics', async (): Promise<void> => {
  const confirm = vi.fn<Window['confirm']>().mockReturnValue(false);
  vi.stubGlobal('confirm', confirm);
  const api = new InMemoryAgentBehaviourApi(); api.current = configuration();
  mountDiagnostics(api);
  await afterPendingUpdates((): void => expect(document.querySelector(patternToggle)).not.toBeNull());

  const guard = beforeNavigate.mock.lastCall?.[0];
  if (!guard) throw new Error('Missing navigation guard');

  const cleanDeparture = navigation(reporting, 'link');
  guard(cleanDeparture);
  expect(cleanDeparture.cancel).not.toHaveBeenCalled();
  expect(confirm).not.toHaveBeenCalled();

  required<HTMLInputElement>(patternToggle).click();
  flushSync();
  const samePage = navigation(diagnostics, 'link');
  guard(samePage);
  expect(samePage.cancel).not.toHaveBeenCalled();
  expect(confirm).not.toHaveBeenCalled();

  const stay = navigation(findings, 'link');
  guard(stay);
  expect(stay.cancel).toHaveBeenCalledOnce();
  expect(confirm).toHaveBeenCalledOnce();

  confirm.mockReturnValue(true);
  const departure = navigation(reporting, 'popstate');
  guard(departure);
  expect(departure.cancel).not.toHaveBeenCalled();
  expect(confirm).toHaveBeenCalledTimes(2);

  const unload = navigation(null, 'leave');
  guard(unload);
  expect(unload.cancel).toHaveBeenCalledOnce();
  expect(confirm).toHaveBeenCalledTimes(2);

  confirm.mockReturnValue(false);
  const legacyReporting = navigation(`${diagnostics}?tab=reporting`, 'link');
  guard(legacyReporting);
  expect(legacyReporting.cancel).toHaveBeenCalledOnce();
  expect(confirm).toHaveBeenCalledTimes(3);
});

test('guards an unfinished pattern category before it is added to the draft', async (): Promise<void> => {
  const confirm = vi.fn<Window['confirm']>().mockReturnValue(false);
  vi.stubGlobal('confirm', confirm);
  const api = new InMemoryAgentBehaviourApi(); api.current = configuration();
  mountDiagnostics(api);
  const editButton = 'button[aria-label="Edit Missing context"]';
  await afterPendingUpdates((): void => expect(document.querySelector(editButton)).not.toBeNull());
  required<HTMLButtonElement>(editButton).click();
  flushSync();
  const category = required<HTMLInputElement>('#pattern-categories');
  category.value = 'unfinished-category';
  category.dispatchEvent(new Event('input', { bubbles: true }));
  expect(document.body.textContent).not.toContain('Unsaved changes');

  const guard = beforeNavigate.mock.lastCall?.[0];
  if (!guard) throw new Error('Missing navigation guard');
  const departure = navigation(reporting, 'link');
  guard(departure);
  expect(departure.cancel).toHaveBeenCalledOnce();
  expect(confirm).toHaveBeenCalledOnce();
});
