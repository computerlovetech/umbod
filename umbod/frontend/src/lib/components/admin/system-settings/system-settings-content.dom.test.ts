import type { beforeNavigate as registerBeforeNavigate } from '$app/navigation';
import { flushSync, mount, tick, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import { afterEach, expect, test, vi } from 'vitest';
import { stubDecisionLocks } from '#lib/components/standalone-setup/decision-locks.test-support.js';
import { pending } from '#lib/components/deletion-review/review.test-support.js';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import type { GroupCatalogue } from '#lib/admin/groups/port.js';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { BooleanSetting } from '#lib/admin/system-settings/domain/boolean-setting.js';
import type { BooleanSettingAdministration } from '#lib/admin/system-settings/boolean-setting-port.js';
import { toggleSnapshot } from './settings.test-support';
import type { ProviderGroupMappings } from '#lib/admin/system-settings/domain/provider-group-mappings.js';
import type { ProviderGroupMappingsAdministration } from '#lib/admin/system-settings/provider-group-mappings-port.js';
import { deferred, InMemoryAgentBehaviourApi } from '#lib/agent-behaviour/in-memory.test-support.js';
import type { Configuration } from '#lib/agent-behaviour/domain/schemas.js';
import type { DirectoryGroups } from '#lib/identity-directory/domain/schemas.js';
import { InMemoryIdentityDirectory } from '#lib/identity-directory/in-memory.test-support.js';
import type { IdentityGroupDirectory } from '#lib/identity-directory/port.js';
import SystemSettingsContent from './SystemSettingsContent.svelte';

type BeforeNavigate = Parameters<Parameters<typeof registerBeforeNavigate>[0]>[0];

const { beforeNavigate } = vi.hoisted(() => ({ beforeNavigate: vi.fn<typeof registerBeforeNavigate>() }));
vi.mock('$app/navigation', () => ({ beforeNavigate }));

const origin = 'http://localhost:3010';
const settingsPath = '/admin/system-settings';
const exposurePath = `${settingsPath}?section=tool-exposure`;
const reportingPath = `${settingsPath}?section=agent-diagnostics`;
const mappingsPath = `${settingsPath}?section=provider-group-mappings`;
const sdkConnectorsPath = `${settingsPath}?section=sdk-connectors`;
const patternsPath = '/admin/agent-diagnostics';

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  beforeNavigate.mockClear();
});

function configuredDiagnostics(): InMemoryAgentBehaviourApi {
  const api = new InMemoryAgentBehaviourApi();
  api.current = {
    revision: 1,
    reporting_enabled: false,
    patterns: [{ id: 'context', name: 'Missing context', description: 'Notice missing facts', assessment_prompt: 'Assess missing facts', inclusion_criteria: '', exclusion_criteria: '', categories: [], polarity: 'neutral', enabled: true }],
    playbooks: [{ id: 'review', name: 'Behaviour review', collection_instructions: 'Collect facts', pattern_ids: ['context'], enabled: true }]
  };
  return api;
}

const filesystemValue: BooleanSetting = { revision: 'approval', value: true, source: 'built_in_default', canSet: true, canReset: true };

type MappingsDependencies = {
  providerGroupMappings: ProviderGroupMappingsAdministration;
  groups: Pick<GroupCatalogue, 'list'>;
  groupDirectory?: IdentityGroupDirectory;
};

const builtInMappings: ProviderGroupMappings = { revision: '26b32c57f25fc6fa8254313a10b28e788c23e9377f03ea62c0252c608faefa74', mappings: [], source: 'built_in_default' };

function mountSettings(api: InMemoryAgentBehaviourApi, path: string, get: BooleanSettingAdministration['get'] = () => Promise.resolve(filesystemValue), mappings: MappingsDependencies = {
  providerGroupMappings: { get: () => Promise.resolve(builtInMappings), update: () => Promise.resolve(builtInMappings) },
  groups: { list: () => Promise.resolve([]) }
}, sdkConnectorSettings: BooleanSettingAdministration = { get: () => Promise.resolve(toggleSnapshot(false, 'initial')), update: vi.fn() }): (nextPath: string) => void {
  const current = writable(new URL(path, origin).searchParams);
  const query = fromStore(current);
  const filesystemSettings = {
    approval: { get, update: () => Promise.resolve(filesystemValue) },
    mcp: { get: () => Promise.resolve(toggleSnapshot(true, 'mcp')), update: vi.fn() }
  };
  component = mount(SystemSettingsContent, {
    target: document.body,
    props: { get query(): URLSearchParams { return query.current; }, filesystemSettings, sdkConnectorSettings, ...mappings, groupDirectory: mappings.groupDirectory ?? new InMemoryIdentityDirectory(), diagnosticsConfiguration: api.configuration }
  });
  return (nextPath: string): void => current.set(new URL(nextPath, origin).searchParams);
}

function element<T extends HTMLElement>(selector: string): T {
  const match = document.querySelector<T>(selector);
  if (!match) throw new Error(`Missing element: ${selector}`);
  return match;
}

function findButton(label: string): HTMLButtonElement | undefined {
  return [...document.querySelectorAll('button')].find((candidate): boolean => candidate.textContent?.trim() === label);
}

function button(label: string): HTMLButtonElement {
  const match = findButton(label);
  if (!match) throw new Error(`Missing button: ${label}`);
  return match;
}

function openInstructions(): HTMLTextAreaElement {
  button('Edit instructions').click();
  flushSync();
  return element<HTMLTextAreaElement>('textarea');
}

function changeInstructions(value: string): void {
  const input = openInstructions();
  input.value = value;
  input.dispatchEvent(new Event('input', { bubbles: true }));
}

function navigation(from: string, to: string | null, type: 'link' | 'popstate' | 'leave'): BeforeNavigate {
  const target = (path: string): NonNullable<BeforeNavigate['to']> => ({
    params: {},
    route: { id: path === patternsPath ? '/admin/agent-diagnostics' : settingsPath },
    url: new URL(path, origin),
    scroll: null
  });
  const details = { from: target(from), to: to ? target(to) : null, willUnload: !to, shallow: false, complete: Promise.resolve(), cancel: vi.fn() };
  if (type === 'link') return { ...details, type, event: new PointerEvent('click') };
  if (type === 'popstate') return { ...details, type, delta: -1, event: new PopStateEvent('popstate') };
  return { ...details, type };
}

test('no longer offers tool exposure in system settings, including old deep links', async (): Promise<void> => {
  mountSettings(configuredDiagnostics(), exposurePath);
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Filesystem'));
  expect(document.querySelector('a[href="' + exposurePath + '"]')).toBeNull();
  expect(document.body.textContent).not.toContain('Tool exposure');
});

test('loads diagnostics once on first visit and preserves both drafts across sections', async (): Promise<void> => {
  const api = configuredDiagnostics();
  const get = vi.spyOn(api.configuration, 'get');
  const navigate = mountSettings(api, settingsPath);
  const toggle = 'input[aria-label="Require approval for MCP file deletion"]';
  await afterPendingUpdates(() => expect(element<HTMLInputElement>(toggle).checked).toBe(true));
  expect(get).not.toHaveBeenCalled();
  element<HTMLInputElement>(toggle).click();

  navigate(reportingPath);
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Collect facts'));
  expect(document.querySelector(toggle)).toBeNull();
  expect(element('aside a[aria-current="location"]').textContent).toMatch(/Agent diagnostics\s*2 settings/);
  const selectedIcon = element('aside a[aria-current="location"] svg path');
  const detail = element('[aria-label="Agent diagnostics settings"]');
  expect(detail.querySelector('header h2')?.textContent).toBe('Agent diagnostics');
  expect(detail.querySelector('header button')).toBeNull();
  expect(detail.querySelector('header svg path')?.getAttribute('d')).toBe(selectedIcon.getAttribute('d'));
  const reportingControl = element('input[aria-label="Enable diagnostic reporting"]');
  const descriptionId = reportingControl.getAttribute('aria-describedby') ?? '';
  expect(document.getElementById(descriptionId)?.textContent).toContain('Let agents submit diagnostic reports through MCP.');
  expect(element(`a[href="${patternsPath}"]`).textContent).toContain('Manage patterns');
  changeInstructions('Draft collection instructions');
  navigate(settingsPath);
  await tick();
  expect(element<HTMLInputElement>(toggle).checked).toBe(false);
  expect(button('Save changes').disabled).toBe(false);

  navigate(reportingPath);
  await tick();
  expect(document.body.textContent).toContain('Draft collection instructions');
  expect(openInstructions().value).toBe('Draft collection instructions');
  expect(button('Save changes').disabled).toBe(false);
  expect(get).toHaveBeenCalledTimes(1);
});

test('loads the SDK connectors section on demand and saves both on and off explicitly', async (): Promise<void> => {
  const get = vi.fn<BooleanSettingAdministration['get']>().mockResolvedValue(toggleSnapshot(false, 'initial'));
  const update = vi.fn<BooleanSettingAdministration['update']>()
    .mockResolvedValueOnce(toggleSnapshot(true, 'updated')).mockResolvedValueOnce(toggleSnapshot(false, 'final'));
  const navigate = mountSettings(configuredDiagnostics(), settingsPath, undefined, undefined, { get, update });
  const link = element<HTMLAnchorElement>(`a[href="${sdkConnectorsPath}"]`);
  expect(get).not.toHaveBeenCalled();

  navigate(link.getAttribute('href') ?? settingsPath);
  const toggle = await afterPendingUpdates(() => element<HTMLInputElement>('input[aria-label="Enable SDK connector authoring"]'));
  expect(link.getAttribute('aria-current')).toBe('location');
  expect(toggle.checked).toBe(false);
  expect(document.body.textContent).toContain('collaborate on drafts and submit revisions using MCP');

  toggle.click();
  await tick();
  expect(update).not.toHaveBeenCalled();
  button('Discard changes').click();
  await tick();
  expect(toggle.checked).toBe(false);

  for (const enabled of [true, false]) {
    toggle.click();
    await tick();
    button('Save changes').click();
    await afterPendingUpdates(() => expect(button('Save changes').disabled).toBe(true));
    expect(toggle.checked).toBe(enabled);
    expect(update).toHaveBeenLastCalledWith({ revision: enabled ? 'initial' : 'updated', operation: 'set', value: enabled }, expect.any(AbortSignal));
  }
  expect(update).toHaveBeenCalledTimes(2);
});

test('does not show Off while loading SDK connector settings has failed', async (): Promise<void> => {
  const get = vi.fn<BooleanSettingAdministration['get']>()
    .mockRejectedValueOnce(new HttpError(503, 'Service unavailable', null))
    .mockResolvedValue(toggleSnapshot(true, 'initial'));
  mountSettings(configuredDiagnostics(), sdkConnectorsPath, undefined, undefined, {
    get, update: vi.fn()
  });
  const selector = 'input[aria-label="Enable SDK connector authoring"]';
  await afterPendingUpdates(() => expect(element('[role="alert"]').textContent).toContain('Could not load SDK connector settings.'));
  expect(document.querySelector(selector)).toBeNull();

  button('Try again').click();
  await afterPendingUpdates(() => expect(element<HTMLInputElement>(selector).checked).toBe(true));
});

test('retains the SDK connector draft after a failed save so it can be retried or discarded', async (): Promise<void> => {
  const update = vi.fn<BooleanSettingAdministration['update']>().mockRejectedValue(new HttpError(503, 'Service unavailable', null));
  mountSettings(configuredDiagnostics(), sdkConnectorsPath, undefined, undefined, {
    get: () => Promise.resolve(toggleSnapshot(false, 'initial')), update
  });
  const toggle = await afterPendingUpdates(() => element<HTMLInputElement>('input[aria-label="Enable SDK connector authoring"]'));
  toggle.click();
  await tick();
  button('Save changes').click();

  await afterPendingUpdates(() => expect(element('[role="alert"]').textContent).toContain('Could not confirm that your changes were saved.'));
  expect(toggle.checked).toBe(true);
  expect(button('Save changes').disabled).toBe(false);
  button('Discard changes').click();
  const selector = 'input[aria-label="Enable SDK connector authoring"]';
  await afterPendingUpdates(() => expect(element<HTMLInputElement>(selector).checked).toBe(false));
});

test('opens instructions on demand and keeps the draft when the editor is closed', async (): Promise<void> => {
  const api = configuredDiagnostics();
  const publish = vi.spyOn(api.configuration, 'publish');
  mountSettings(api, reportingPath);
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Collect facts'));
  expect(document.querySelector('textarea')).toBeNull();
  expect(button('Edit instructions').getAttribute('aria-expanded')).toBe('false');
  expect(button('Save changes').disabled).toBe(true);
  expect(findButton('Discard changes')).toBeUndefined();

  changeInstructions('Collect facts, not guesses');
  await tick();
  expect(button('Close editor').getAttribute('aria-expanded')).toBe('true');
  button('Close editor').click();
  await tick();
  expect(document.querySelector('textarea')).toBeNull();
  expect(document.body.textContent).toContain('Collect facts, not guesses');
  const save = button('Save changes');
  const reporting = element('section[aria-label="Reporting settings"]');
  expect(save.disabled).toBe(false);
  expect(reporting.compareDocumentPosition(save) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(reporting.contains(save)).toBe(false);
  expect(publish).not.toHaveBeenCalled();

  button('Discard changes').click();
  await tick();
  expect(document.body.textContent).not.toContain('Collect facts, not guesses');
  expect(button('Save changes').disabled).toBe(true);
  expect(findButton('Discard changes')).toBeUndefined();
  expect(openInstructions().value).toBe('Collect facts');
});

test('directs administrators to pattern management when reporting has not been configured', async (): Promise<void> => {
  mountSettings(new InMemoryAgentBehaviourApi(), reportingPath);
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('No reporting settings configured.'));
  expect(element(`a[href="${patternsPath}"]`).textContent).toContain('Manage patterns');
  expect(document.querySelector('textarea')).toBeNull();
  expect(button('Save changes').disabled).toBe(true);
  expect(findButton('Discard changes')).toBeUndefined();
});

test('finishes saving from a direct Reporting settings URL while Filesystem is showing', async (): Promise<void> => {
  const api = configuredDiagnostics();
  const saved = deferred<Configuration>();
  const publish = vi.spyOn(api.configuration, 'publish').mockReturnValue(saved.promise);
  const navigate = mountSettings(api, reportingPath);
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Collect facts'));
  expect(element('section[aria-label="Reporting settings"]').textContent).toContain('Enable diagnostic reporting');
  expect(document.querySelector('[aria-labelledby="diagnostic-patterns-title"]')).toBeNull();
  expect(document.body.textContent).not.toContain('Add pattern');
  expect(element(`a[href="${patternsPath}"]`).textContent).toContain('Manage patterns');

  changeInstructions('Saved instructions');
  await tick();
  button('Save changes').click();
  expect(publish).toHaveBeenCalledExactlyOnceWith({
    expected_revision: api.current.revision,
    reporting_enabled: false,
    patterns: api.current.patterns,
    playbooks: [{ ...api.current.playbooks[0], collection_instructions: 'Saved instructions' }]
  }, expect.any(AbortSignal));
  const request = publish.mock.calls[0]?.[1];
  expect(request).toBeInstanceOf(AbortSignal);
  await tick();
  expect(button('Save changes').disabled).toBe(true);
  expect(button('Discard changes').disabled).toBe(true);
  navigate(settingsPath);
  await tick();
  expect(request?.aborted).toBe(false);
  saved.resolve({ ...api.current, revision: 2, playbooks: [{ ...api.current.playbooks[0], collection_instructions: 'Saved instructions' }] });
  navigate(reportingPath);
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Changes saved'));
  expect(document.body.textContent).toContain('Saved instructions');
  expect(openInstructions().value).toBe('Saved instructions');
  expect(button('Save changes').disabled).toBe(true);
  expect(findButton('Discard changes')).toBeUndefined();
});

test('confirms departure to pattern management only when reporting changes are unsaved', async (): Promise<void> => {
  const confirm = vi.fn<Window['confirm']>().mockReturnValue(false);
  vi.stubGlobal('confirm', confirm);
  mountSettings(configuredDiagnostics(), reportingPath);
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Collect facts'));
  const guard = beforeNavigate.mock.lastCall?.[0];
  if (!guard) throw new Error('Missing navigation guard');

  const cleanDeparture = navigation(reportingPath, patternsPath, 'link');
  guard(cleanDeparture);
  expect(cleanDeparture.cancel).not.toHaveBeenCalled();
  expect(confirm).not.toHaveBeenCalled();
  changeInstructions('Unsaved instructions');

  const switchSection = navigation(reportingPath, settingsPath, 'popstate');
  guard(switchSection);
  expect(switchSection.cancel).not.toHaveBeenCalled();
  expect(confirm).not.toHaveBeenCalled();

  const stay = navigation(reportingPath, patternsPath, 'link');
  guard(stay);
  expect(confirm).toHaveBeenCalledTimes(1);
  expect(stay.cancel).toHaveBeenCalledTimes(1);
  confirm.mockReturnValue(true);
  const departure = navigation(reportingPath, patternsPath, 'link');
  guard(departure);
  expect(departure.cancel).not.toHaveBeenCalled();
  const unload = navigation(reportingPath, null, 'leave');
  guard(unload);
  expect(unload.cancel).toHaveBeenCalledTimes(1);
  expect(confirm).toHaveBeenCalledTimes(2);
});

test('clears the diagnostics draft and hides its navigation after the diagnostics API reports access loss', async (): Promise<void> => {
  const api = configuredDiagnostics();
  vi.spyOn(api.configuration, 'publish').mockRejectedValue(new HttpError(403, 'Forbidden', null));
  const navigate = mountSettings(api, reportingPath);
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Collect facts'));
  changeInstructions('Unsaved instructions');
  await tick();
  button('Save changes').click();

  await afterPendingUpdates(() => expect(element('[role="alert"]').textContent).toContain('Administration access is no longer available'));
  expect(document.querySelector(`textarea, a[href="${patternsPath}"], a[href="${reportingPath}"]`)).toBeNull();
  expect(document.body.textContent).not.toContain('Unsaved instructions');
  navigate(settingsPath);
  await tick();
  expect(element<HTMLInputElement>('input[aria-label="Require approval for MCP file deletion"]').checked).toBe(true);
});

test('still allows diagnostics configuration when the Filesystem API denies access', async (): Promise<void> => {
  const navigate = mountSettings(configuredDiagnostics(), settingsPath, async (): Promise<BooleanSetting> => {
    throw new HttpError(403, 'Forbidden', null);
  });
  await afterPendingUpdates(() => expect(element('[role="alert"]').textContent).toContain('You do not have permission'));
  expect(document.querySelector('input[type="checkbox"]')).toBeNull();

  navigate(reportingPath);
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Collect facts'));
  expect(element(`a[href="${patternsPath}"]`).textContent).toContain('Manage patterns');
});

test('aborts diagnostics work when the identity-scoped content is destroyed', async (): Promise<void> => {
  const api = configuredDiagnostics();
  const pending = deferred<Configuration>();
  const get = vi.spyOn(api.configuration, 'get').mockReturnValue(pending.promise);
  mountSettings(api, reportingPath);
  await tick();
  const request = get.mock.calls[0]?.[0];
  expect(request?.aborted).toBe(false);
  if (!component) throw new Error('Missing settings component');
  await unmount(component);
  component = undefined;
  expect(request?.aborted).toBe(true);
  pending.resolve(api.current);
  await tick();
  expect(document.querySelector('section[aria-label="System settings workspace"]')).toBeNull();
});

const registeredGroup = { instance_id: 'a'.repeat(32), group_id: 'registered-team', label: 'Registered Team', description: '', revision: 1 };
const savedMappings: ProviderGroupMappings = {
  revision: '1'.repeat(64),
  source: 'admin_override',
  mappings: [{ external_value: ' Maintainer\nTier 2 ', group_id: registeredGroup.group_id }]
};

function mappingsAdministration(initial: ProviderGroupMappings): ProviderGroupMappingsAdministration {
  let current = initial;
  const key = (source: ProviderGroupMappings['source'], mappings: ProviderGroupMappings['mappings']): string =>
    JSON.stringify([source, mappings.map(({ external_value, group_id }): string[] => [external_value, group_id])]);
  const revisions = new Map([
    [key(builtInMappings.source, builtInMappings.mappings), builtInMappings.revision],
    [key(initial.source, initial.mappings), initial.revision]
  ]);
  let nextRevision = 1;
  function overrideRevision(mappings: ProviderGroupMappings['mappings']): string {
    const snapshot = key('admin_override', mappings);
    const known = revisions.get(snapshot);
    if (known) return known;
    let revision: string;
    do {
      revision = (nextRevision++).toString(16).padStart(64, '0');
    } while (revision === initial.revision);
    revisions.set(snapshot, revision);
    return revision;
  }
  return {
    get: (): Promise<ProviderGroupMappings> => Promise.resolve(current),
    update: (patch): Promise<ProviderGroupMappings> => {
      if (patch.expected_revision !== current.revision) return Promise.reject(new HttpError(409, 'Conflict', null));
      current = {
        mappings: patch.mappings, source: 'admin_override', revision: overrideRevision(patch.mappings)
      };
      return Promise.resolve(current);
    }
  };
}

test('mapping revisions identify snapshots and reject stale writes without changing the saved override', async (): Promise<void> => {
  const api = mappingsAdministration(builtInMappings);
  const { signal } = new AbortController();
  const first = await api.update({ operation: 'set', expected_revision: builtInMappings.revision, mappings: [] }, signal);
  const second = await api.update({ operation: 'set', expected_revision: first.revision, mappings: savedMappings.mappings }, signal);
  expect(first.revision).toMatch(/^[0-9a-f]{64}$/);
  expect(second.revision).toMatch(/^[0-9a-f]{64}$/);
  expect(new Set([builtInMappings.revision, first.revision, second.revision]).size).toBe(3);
  await expect(api.update({ operation: 'set', expected_revision: first.revision, mappings: [] }, signal)).rejects.toMatchObject({ status: 409 });
  expect(await api.get(signal)).toEqual(second);
  expect(await api.update({ operation: 'set', expected_revision: second.revision, mappings: savedMappings.mappings }, signal)).toEqual(second);
});

test('reviews an empty override, restores focus on cancel and reloads live mappings after a reset receipt', async (): Promise<void> => {
  stubDecisionLocks();
  const target = { ...savedMappings, mappings: [] };
  const review = {
    ...pending(), operation: 'reset_provider_group_mappings', target, receipt: null,
    consequences: ['Remove the saved mapping override.']
  };
  const prepared = { ...review, interaction_id: crypto.randomUUID() };
  const send = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(review))
    .mockResolvedValueOnce(Response.json({ ...review, status: 'cancelled', next_action: 'new_request' }))
    .mockResolvedValueOnce(Response.json(prepared));
  vi.stubGlobal('fetch', send);
  const providerGroupMappings = mappingsAdministration(savedMappings);
  vi.spyOn(providerGroupMappings, 'get').mockResolvedValueOnce(target);
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, { providerGroupMappings, groups: { list: () => Promise.resolve([]) } });
  const reset = await afterPendingUpdates(() => button('Reset to built-in default'));
  reset.click();
  await vi.waitFor(() => button('Cancel reset'));
  expect(document.body.textContent).toContain(review.consequences[0]);
  expect(send).toHaveBeenCalledExactlyOnceWith('/api/admin/action-reviews', expect.objectContaining({
    body: JSON.stringify({ operation: review.operation, expected_revision: target.revision })
  }));
  expect(button('Add mapping').disabled).toBe(true);
  button('Cancel reset').click();
  await vi.waitFor(() => expect(document.activeElement).toBe(reset));
  reset.click();
  await vi.waitFor(() => button('Reset mappings'));
  send.mockResolvedValueOnce(Response.json({
    ...prepared, status: 'completed', mutation: 'completed', next_action: 'none', receipt: builtInMappings
  }));
  button('Reset mappings').click();
  await vi.waitFor(() => expect(mappingRow().textContent).toContain(savedMappings.mappings[0].external_value));
});

test.each(['lost decision', 'revoked access'])('rechecks mappings before editing after dismissing a reset: %s', async (failure): Promise<void> => {
  stubDecisionLocks();
  const review = {
    ...pending(), interaction_id: crypto.randomUUID(), operation: 'reset_provider_group_mappings',
    target: savedMappings, receipt: null
  };
  const send = vi.fn<typeof fetch>();
  if (failure === 'lost decision') {
    send.mockResolvedValueOnce(Response.json(review)).mockRejectedValue(new Error('Disconnected'));
  } else {
    send.mockResolvedValueOnce(new Response(null, { status: 404 }));
  }
  vi.stubGlobal('fetch', send);
  const refresh = Promise.withResolvers<ProviderGroupMappings>();
  const providerGroupMappings = mappingsAdministration(savedMappings);
  const get = vi.spyOn(providerGroupMappings, 'get').mockResolvedValueOnce(savedMappings).mockReturnValueOnce(refresh.promise);
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, { providerGroupMappings, groups: { list: () => Promise.resolve([]) } });
  (await afterPendingUpdates(() => button('Reset to built-in default'))).click();
  if (failure === 'lost decision') {
    (await vi.waitFor(() => button('Reset mappings'))).click();
    await vi.waitFor(() => button('Check status'));
  } else {
    await vi.waitFor(() => expect(document.body.textContent).toContain('Could not prepare'));
  }
  element<HTMLButtonElement>('dialog button[aria-label="Close"]').click();
  await tick();
  expect(get).toHaveBeenCalledTimes(2);
  expect(findButton('Add mapping')).toBeUndefined();
  expect(document.body.textContent).not.toContain(savedMappings.mappings[0].external_value);
  if (failure === 'lost decision') {
    refresh.resolve(builtInMappings);
    await afterPendingUpdates(() => expect(button('Add mapping').disabled).toBe(false));
    expect(document.body.textContent).not.toContain('reset to the built-in default');
    expect(send.mock.calls.map(([, options]) => options?.method)).toEqual(['POST', 'POST', 'GET']);
  } else {
    refresh.reject(new HttpError(403, 'Forbidden', null));
    await afterPendingUpdates(() => expect(element('[role="alert"]').textContent).toContain('permission'));
    expect(findButton('Add mapping')).toBeUndefined();
  }
});

const mappingDialogSelector = 'dialog[role="dialog"][open]';

function mappingRow(mapping = 1): HTMLLIElement {
  const row = document.querySelectorAll<HTMLLIElement>('ul[aria-label="Group mappings"] > li')[mapping - 1];
  if (!row) throw new Error(`Missing mapping row: ${mapping}`);
  return row;
}

function editMappingButton(mapping = 1): HTMLButtonElement {
  return element<HTMLButtonElement>(`button[aria-label="Edit mapping ${mapping}"]`);
}

async function openMappingDialog(opener: HTMLButtonElement, title: 'Add mapping' | 'Edit mapping'): Promise<HTMLDialogElement> {
  opener.focus();
  opener.click();
  await tick();
  const dialog = element<HTMLDialogElement>(mappingDialogSelector);
  expect(document.getElementById(dialog.getAttribute('aria-labelledby') ?? '')?.textContent).toBe(title);
  return dialog;
}

async function openMappingEditor(mapping = 1): Promise<HTMLButtonElement> {
  const opener = await afterPendingUpdates(() => {
    const edit = editMappingButton(mapping);
    expect(edit.disabled).toBe(false);
    return edit;
  });
  await openMappingDialog(opener, 'Edit mapping');
  return opener;
}

function mappingField(label: string): HTMLElement | null | undefined {
  const dialog = element<HTMLDialogElement>(mappingDialogSelector);
  return [...dialog.querySelectorAll('label')].find((candidate): boolean => candidate.textContent?.trim() === label)?.control;
}

function providerValueField(): HTMLTextAreaElement {
  const field = mappingField('Provider value');
  if (!(field instanceof HTMLTextAreaElement)) throw new Error('Missing provider value field');
  return field;
}

function groupField(): HTMLButtonElement {
  const field = mappingField('Umbod group');
  if (!(field instanceof HTMLButtonElement)) throw new Error('Missing Umbod group field');
  return field;
}

async function selectRegisteredGroup(label = 'Registered Team (registered-team)'): Promise<void> {
  groupField().click();
  await tick();
  const option = [...document.querySelectorAll<HTMLElement>('[role="option"]')].find((entry): boolean => entry.textContent?.trim() === label);
  if (!option) throw new Error(`Missing registered group option: ${label}`);
  option.click();
  await tick();
}

async function submitMapping(): Promise<void> {
  const save = button('Save mapping');
  expect(save.disabled).toBe(false);
  save.click();
  await tick();
}

function expectNoMappingFooter(): void {
  for (const label of ['Apply mapping', 'Save group mappings', 'Save changes', 'Discard changes']) {
    expect(findButton(label)).toBeUndefined();
  }
}

function changeProviderValue(value: string): void {
  const field = providerValueField();
  field.value = value;
  field.dispatchEvent(new Event('input', { bubbles: true }));
}

function observedGroups(values: string[], hasMore = false): DirectoryGroups {
  const seenAt = '2026-01-01T00:00:00Z';
  return { issuer: 'issuer', claim: 'groups', groups: values.map((value) => ({ value, first_seen_at: seenAt, last_seen_at: seenAt })), has_more: hasMore };
}

function observedList(): HTMLElement | null {
  const id = providerValueField().getAttribute('aria-controls');
  return id ? document.getElementById(id) : null;
}

function observedOption(value: string): HTMLElement {
  const option = [...(observedList()?.querySelectorAll<HTMLElement>('[role="option"]') ?? [])]
    .find((entry): boolean => entry.textContent === value);
  if (!option) throw new Error(`Missing observed provider value: ${value}`);
  return option;
}

function dismissObservedList(): void {
  providerValueField().dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
}

test('opens and cancels adding a mapping without writing or creating a row', async (): Promise<void> => {
  const providerGroupMappings = mappingsAdministration(builtInMappings);
  const update = vi.spyOn(providerGroupMappings, 'update');
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings, groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  await afterPendingUpdates(() => expect(button('Add mapping').disabled).toBe(false));
  const add = button('Add mapping');
  const settings = element('section[aria-label="Group mapping settings"]');
  const dialog = await openMappingDialog(add, 'Add mapping');
  expect(dialog.textContent).toMatch(/changes who can access Umbod groups/i);
  expect(providerValueField().value).toBe('');
  expect(groupField().textContent).toContain('Select a group');
  expect(button('Save mapping').disabled).toBe(true);

  await selectRegisteredGroup();
  for (const invalid of ['   ', '\ud800']) {
    changeProviderValue(invalid);
    await tick();
    expect(button('Save mapping').disabled).toBe(true);
  }
  changeProviderValue('Unsaved provider value');
  await tick();
  expect(button('Save mapping').disabled).toBe(false);
  expect(settings.textContent).toContain('No mappings.');
  expectNoMappingFooter();

  button('Cancel').click();
  await tick();
  expect(document.querySelector(mappingDialogSelector)).toBeNull();
  await afterPendingUpdates(() => expect(document.activeElement).toBe(add));
  expect(settings.textContent).toContain('No mappings.');
  expect(settings.querySelector('ul[aria-label="Group mappings"]')?.textContent).toBe('No mappings.');
  expect(update).not.toHaveBeenCalled();
});

test('displays read-only mapping rows and cancels an edit without writing', async (): Promise<void> => {
  const providerGroupMappings = mappingsAdministration(savedMappings);
  const update = vi.spyOn(providerGroupMappings, 'update');
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings, groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  const original = savedMappings.mappings[0].external_value;
  const row = await afterPendingUpdates(() => mappingRow());
  expect(row.textContent).toContain(original);
  await afterPendingUpdates(() => expect(row.textContent).toContain('Registered Team (registered-team)'));
  const settings = element('section[aria-label="Group mapping settings"]');
  expect(settings.querySelector('input, textarea, select, [role="combobox"]')).toBeNull();
  expect(document.querySelector(mappingDialogSelector)).toBeNull();

  const edit = await openMappingEditor();
  expect(row.contains(edit)).toBe(true);
  expect(edit.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
  expect(providerValueField().value).toBe(original);
  expect(groupField().textContent).toContain('Registered Team (registered-team)');
  expect(row.querySelector('input, textarea, select, [role="combobox"]')).toBeNull();
  changeProviderValue('Unsaved edit');
  await tick();
  expect(button('Save mapping').disabled).toBe(false);
  expect(row.textContent).not.toContain('Unsaved edit');

  element<HTMLDialogElement>(mappingDialogSelector).dispatchEvent(new Event('cancel', { cancelable: true }));
  await tick();
  expect(document.querySelector(mappingDialogSelector)).toBeNull();
  await afterPendingUpdates(() => expect(document.activeElement).toBe(edit));
  expect(row.textContent).toContain(original);
  expect(update).not.toHaveBeenCalled();
});

test('saves the exact observed provider value and publishes only the edited row after success', async (): Promise<void> => {
  const exactValue = ' / Support\r\nTier 2 ';
  const directory = new InMemoryIdentityDirectory(observedGroups([exactValue]));
  const list = vi.spyOn(directory, 'list');
  const first = savedMappings.mappings[0];
  const second = { external_value: 'Old provider value', group_id: registeredGroup.group_id };
  const providerGroupMappings = mappingsAdministration({ ...savedMappings, mappings: [first, second] });
  const get = vi.spyOn(providerGroupMappings, 'get');
  const pending = deferred<ProviderGroupMappings>();
  const update = vi.spyOn(providerGroupMappings, 'update').mockReturnValueOnce(pending.promise);
  const updatedMappings = [first, { ...second, external_value: exactValue }];
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    groupDirectory: directory, providerGroupMappings, groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  await afterPendingUpdates(() => expect(mappingRow(2).textContent).toContain(second.external_value));
  expect(list).not.toHaveBeenCalled();
  const edit = await openMappingEditor(2);
  const dialog = element<HTMLDialogElement>(mappingDialogSelector);
  expect(dialog.textContent).toMatch(/changes who can access Umbod groups/i);
  providerValueField().focus();
  const option = await afterPendingUpdates(() => observedOption(exactValue));
  expect(observedList()?.textContent).toContain('Observed from logins');
  expect(option.textContent).toBe(exactValue);
  option.click();
  await tick();
  expect(observedList()).toBeNull();
  expect(providerValueField().value).toBe(' / Support\nTier 2 ');
  expect(mappingRow(2).textContent).toContain(second.external_value);
  expect(update).not.toHaveBeenCalled();

  await submitMapping();
  await afterPendingUpdates(() => expect(update).toHaveBeenCalledExactlyOnceWith({ operation: 'set', expected_revision: savedMappings.revision, mappings: updatedMappings }, expect.any(AbortSignal)));
  expect(get).toHaveBeenCalledOnce();
  expect(element(mappingDialogSelector)).toBe(dialog);
  expect(document.querySelector('dialog[role="alertdialog"][open]')).toBeNull();
  expect(mappingRow(2).textContent).toContain(second.external_value);
  dialog.dispatchEvent(new Event('cancel', { cancelable: true }));
  await tick();
  expect(element(mappingDialogSelector)).toBe(dialog);

  pending.resolve({ revision: '2'.repeat(64), source: 'admin_override', mappings: updatedMappings });
  await afterPendingUpdates(() => expect(document.activeElement).toBe(edit));
  expect(document.querySelector('dialog[open]')).toBeNull();
  expect(mappingRow().textContent).toContain(first.external_value);
  expect(mappingRow(2).textContent).toContain(exactValue);

  const next = [first, { ...second, external_value: 'Next edit' }];
  update.mockResolvedValueOnce({ ...savedMappings, revision: '3'.repeat(64), mappings: next });
  await openMappingEditor(2);
  changeProviderValue('Next edit');
  await tick();
  await submitMapping();
  await afterPendingUpdates(() => expect(mappingRow(2).textContent).toContain('Next edit'));
  expect(update).toHaveBeenNthCalledWith(2, {
    operation: 'set', expected_revision: '2'.repeat(64), mappings: next
  }, expect.any(AbortSignal));
  expect(get).toHaveBeenCalledOnce();
});

test('filters the observed list as the provider draft changes and ignores obsolete results', async (): Promise<void> => {
  const initial = deferred<DirectoryGroups>();
  const latest = deferred<DirectoryGroups>();
  const list = vi.fn<IdentityGroupDirectory['list']>().mockReturnValueOnce(initial.promise).mockReturnValueOnce(latest.promise);
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    groupDirectory: { list }, providerGroupMappings: mappingsAdministration(savedMappings), groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  await openMappingEditor();
  providerValueField().focus();
  await tick();
  expect(list).toHaveBeenNthCalledWith(1, { query: '', limit: 50 });
  changeProviderValue('New');
  await afterPendingUpdates(() => expect(list).toHaveBeenNthCalledWith(2, { query: 'New', limit: 50 }));
  latest.resolve(observedGroups(['New exact'], true));
  await afterPendingUpdates(() => expect(observedOption('New exact')).toBeTruthy());
  expect(observedList()?.textContent).toMatch(/narrow/i);
  initial.resolve(observedGroups(['Obsolete']));
  await tick();
  expect(observedList()?.textContent).not.toContain('Obsolete');
  expect(observedOption('New exact')).toBeTruthy();
  expect(providerValueField().value).toBe('New');
});

test('ignores a dismissed lookup after opening the picker for another mapping', async (): Promise<void> => {
  const first = deferred<DirectoryGroups>();
  const list = vi.fn<IdentityGroupDirectory['list']>().mockReturnValueOnce(first.promise).mockResolvedValueOnce(observedGroups(['Current']));
  const second = { external_value: 'Second mapping', group_id: registeredGroup.group_id };
  const providerGroupMappings = mappingsAdministration({ ...savedMappings, mappings: [...savedMappings.mappings, second] });
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    groupDirectory: { list }, providerGroupMappings, groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  await openMappingEditor();
  providerValueField().focus();
  await afterPendingUpdates(() => expect(list).toHaveBeenCalledTimes(1));
  button('Cancel').click();
  await tick();
  expect(document.querySelector(mappingDialogSelector)).toBeNull();

  await openMappingEditor(2);
  expect(providerValueField().value).toBe(second.external_value);
  providerValueField().focus();
  await afterPendingUpdates(() => expect(observedOption('Current')).toBeTruthy());
  first.resolve(observedGroups(['Dismissed']));
  await tick();
  expect(observedList()?.textContent).not.toContain('Dismissed');
  observedOption('Current').click();
  await tick();
  expect(providerValueField().value).toBe('Current');
  expect(mappingRow().textContent).toContain(savedMappings.mappings[0].external_value);
  expect(mappingRow(2).textContent).toContain(second.external_value);
});

test.each([new AuthenticationRequiredError(), new HttpError(403, '', null)])('hides mapping controls if the observed group lookup reports lost access: %s', async (error): Promise<void> => {
  const list = vi.fn<IdentityGroupDirectory['list']>().mockRejectedValue(error);
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    groupDirectory: { list }, providerGroupMappings: mappingsAdministration(savedMappings), groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  await openMappingEditor();
  providerValueField().focus();
  await afterPendingUpdates(() => expect(element('[role="alert"]').textContent).toMatch(/sign in again|do not have permission/i));
  expect(document.querySelector(mappingDialogSelector)).toBeNull();
  expect(document.querySelector('[role="listbox"]')).toBeNull();
  expect(findButton('Add mapping')).toBeUndefined();
  expect(document.activeElement).toBe(element('[role="alert"]'));
});

test('keeps manual provider entry and save available after a directory failure', async (): Promise<void> => {
  const list = vi.fn<IdentityGroupDirectory['list']>().mockRejectedValue(new Error('Directory unavailable'));
  const providerGroupMappings = mappingsAdministration(savedMappings);
  const update = vi.spyOn(providerGroupMappings, 'update');
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    groupDirectory: { list }, providerGroupMappings, groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  await openMappingEditor();
  providerValueField().focus();
  await afterPendingUpdates(() => expect(observedList()?.textContent).toMatch(/could not load/i));
  expect(providerValueField().disabled).toBe(false);
  changeProviderValue('Not observed');
  dismissObservedList();
  await tick();
  expect(observedList()).toBeNull();
  await submitMapping();
  await afterPendingUpdates(() => expect(update).toHaveBeenCalledExactlyOnceWith({
    operation: 'set', expected_revision: savedMappings.revision, mappings: [{ ...savedMappings.mappings[0], external_value: 'Not observed' }]
  }, expect.any(AbortSignal)));
});

test('warns before deleting and saves the confirmed deletion immediately', async (): Promise<void> => {
  const providerGroupMappings = mappingsAdministration(savedMappings);
  const get = vi.spyOn(providerGroupMappings, 'get');
  const pending = deferred<ProviderGroupMappings>();
  const update = vi.spyOn(providerGroupMappings, 'update').mockReturnValueOnce(pending.promise);
  const navigate = mountSettings(configuredDiagnostics(), settingsPath, undefined, {
    providerGroupMappings, groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  const link = await afterPendingUpdates(() => element<HTMLAnchorElement>(`a[href="${mappingsPath}"]`));
  expect(get).not.toHaveBeenCalled();
  navigate(link.getAttribute('href') ?? settingsPath);

  const original = savedMappings.mappings[0].external_value;
  await afterPendingUpdates(() => expect(mappingRow().textContent).toContain(original));
  expect(link.getAttribute('aria-current')).toBe('location');
  const settings = element('section[aria-label="Group mapping settings"]');
  expect(settings.querySelector('header h2')?.textContent).toBe('Group mappings');
  expect(settings.textContent).toContain('Provider values grant group access only through saved mappings.');
  expect(button('Reset to built-in default').disabled).toBe(false);
  const add = button('Add mapping');
  expect(settings.querySelector('header')?.contains(add)).toBe(true);
  expect(add.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
  const records = element('ul[aria-label="Group mappings"]');
  expect(records.previousElementSibling?.textContent).toMatch(/Provider value\s+Umbod group\s+Actions/);
  expectNoMappingFooter();

  const remove = element<HTMLButtonElement>('button[aria-label="Remove mapping 1"]');
  expect(mappingRow().contains(remove)).toBe(true);
  expect(remove.hasAttribute('title')).toBe(false);
  expect(remove.nextElementSibling?.getAttribute('role')).toBe('tooltip');
  expect(remove.nextElementSibling?.textContent).toBe('Remove mapping 1');
  expect(remove.textContent?.trim()).toBe('');
  expect(remove.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
  remove.focus();
  remove.click();
  await tick();
  const dialog = element<HTMLDialogElement>('dialog[role="alertdialog"][open]');
  expect(document.getElementById(dialog.getAttribute('aria-labelledby') ?? '')?.textContent).toBe('Delete mapping?');
  const description = document.getElementById(dialog.getAttribute('aria-describedby') ?? '');
  expect(description?.textContent).toContain('Maintainer');
  expect(description?.textContent).toContain('Registered Team (registered-team)');
  expect(document.activeElement).toBe(button('Cancel'));
  expect(description?.textContent).toContain('may lose access to the Umbod group');
  expect(description?.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
  expect(mappingRow().textContent).toContain(original);
  expect(update).not.toHaveBeenCalled();

  button('Cancel').click();
  await tick();
  expect(document.querySelector('dialog')).toBeNull();
  await afterPendingUpdates(() => expect(document.activeElement).toBe(remove));
  expect(mappingRow().textContent).toContain(original);
  expect(update).not.toHaveBeenCalled();

  remove.click();
  await tick();
  button('Delete mapping').click();
  await tick();
  await afterPendingUpdates(() => expect(update).toHaveBeenCalledExactlyOnceWith({ operation: 'set', expected_revision: savedMappings.revision, mappings: [] }, expect.any(AbortSignal)));
  expect(get).toHaveBeenCalledOnce();
  expect(document.querySelector('dialog[open]')).not.toBeNull();
  expect(mappingRow().textContent).toContain(original);

  pending.resolve({ revision: '2'.repeat(64), source: 'admin_override', mappings: [] });
  await afterPendingUpdates(() => expect(document.activeElement).toBe(add));
  expect(document.querySelector('dialog[open]')).toBeNull();
  expect(settings.textContent).toContain('No mappings.');
  expectNoMappingFooter();
});

test('rejects an exact duplicate pair but saves the same provider value for another group', async (): Promise<void> => {
  const secondGroup = { ...registeredGroup, instance_id: 'b'.repeat(32), group_id: 'second-team', label: 'Second Team' };
  const [original] = savedMappings.mappings;
  const providerGroupMappings = mappingsAdministration(savedMappings);
  const update = vi.spyOn(providerGroupMappings, 'update');
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings, groups: { list: () => Promise.resolve([registeredGroup, secondGroup]) }
  });

  const add = await afterPendingUpdates(() => {
    const control = button('Add mapping');
    expect(control.disabled).toBe(false);
    return control;
  });
  const dialog = await openMappingDialog(add, 'Add mapping');
  changeProviderValue(original.external_value);
  await selectRegisteredGroup();
  expect(dialog.textContent).toContain('Remove duplicate mappings before saving.');
  expect(button('Save mapping').disabled).toBe(true);
  expect(update).not.toHaveBeenCalled();

  await selectRegisteredGroup('Second Team (second-team)');
  await submitMapping();
  await afterPendingUpdates(() => expect(mappingRow(2).textContent).toContain('Second Team (second-team)'));
  expect(update).toHaveBeenCalledExactlyOnceWith({
    operation: 'set', expected_revision: savedMappings.revision, mappings: [original, { ...original, group_id: secondGroup.group_id }]
  }, expect.any(AbortSignal));
});

test('deletes only the selected group when mappings share a provider value', async (): Promise<void> => {
  const secondGroup = { ...registeredGroup, instance_id: 'b'.repeat(32), group_id: 'second-team', label: 'Second Team' };
  const [firstMapping] = savedMappings.mappings;
  const providerGroupMappings = mappingsAdministration({
    ...savedMappings,
    mappings: [firstMapping, { ...firstMapping, group_id: secondGroup.group_id }]
  });
  const update = vi.spyOn(providerGroupMappings, 'update');
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings, groups: { list: () => Promise.resolve([registeredGroup, secondGroup]) }
  });
  const remove = await afterPendingUpdates(() => {
    const control = element<HTMLButtonElement>('button[aria-label="Remove mapping 2"]');
    expect(control.disabled).toBe(false);
    return control;
  });
  remove.click();
  await tick();
  expect(element('dialog[open]').textContent).toContain('Second Team (second-team)');
  button('Delete mapping').click();
  await afterPendingUpdates(() => expect(document.querySelector('dialog[open]')).toBeNull());
  expect(update).toHaveBeenCalledExactlyOnceWith({ operation: 'set', expected_revision: savedMappings.revision, mappings: [firstMapping] }, expect.any(AbortSignal));
  expect(mappingRow().textContent).toContain('Registered Team (registered-team)');
  expect(document.querySelector('ul[aria-label="Group mappings"]')?.textContent).not.toContain('Second Team');
});

test('keeps rules visible after a catalogue failure and lets an unavailable group be replaced', async (): Promise<void> => {
  const stale: ProviderGroupMappings = {
    ...savedMappings,
    mappings: [{ external_value: 'Maintainer', group_id: 'removed-team' }]
  };
  const providerGroupMappings = mappingsAdministration(stale);
  const update = vi.spyOn(providerGroupMappings, 'update');
  const list = vi.fn<GroupCatalogue['list']>()
    .mockRejectedValueOnce(new Error('Groups unavailable'))
    .mockResolvedValue([registeredGroup]);
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, { providerGroupMappings, groups: { list } });

  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Could not load registered groups.'));
  expect(mappingRow().textContent).toContain('removed-team');
  expect(editMappingButton().disabled).toBe(true);

  button('Retry loading groups').click();
  await afterPendingUpdates(() => expect(mappingRow().textContent).toContain('removed-team (unavailable)'));
  await openMappingEditor();
  expect(groupField().textContent).toContain('removed-team (unavailable)');
  const editedValue = ' Support\nTier 2\nEscalation ';
  changeProviderValue(editedValue);
  await tick();
  expect(button('Save mapping').disabled).toBe(true);

  await selectRegisteredGroup();
  expect(groupField().textContent).toContain('Registered Team (registered-team)');
  await submitMapping();
  await afterPendingUpdates(() => expect(update).toHaveBeenCalledWith({
    operation: 'set', expected_revision: savedMappings.revision, mappings: [{ external_value: editedValue, group_id: registeredGroup.group_id }]
  }, expect.any(AbortSignal)));
  await afterPendingUpdates(() => expect(mappingRow().textContent).toContain(editedValue));
});

test('recognizes a previously unavailable target when it is registered before returning to mappings', async (): Promise<void> => {
  const list = vi.fn<GroupCatalogue['list']>().mockResolvedValueOnce([]).mockResolvedValue([registeredGroup]);
  const navigate = mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings: mappingsAdministration(savedMappings), groups: { list }
  });
  await afterPendingUpdates(() => expect(mappingRow().textContent).toContain('registered-team (unavailable)'));
  navigate(settingsPath);
  await tick();
  navigate(mappingsPath);
  await afterPendingUpdates(() => expect(mappingRow().textContent).toContain('Registered Team (registered-team)'));
  expect(list).toHaveBeenCalledTimes(2);
});

test('refreshes saved mappings when returning to the section', async (): Promise<void> => {
  const providerGroupMappings = mappingsAdministration(savedMappings);
  const get = vi.spyOn(providerGroupMappings, 'get');
  const navigate = mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings, groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  const [original] = savedMappings.mappings;
  await afterPendingUpdates(() => expect(mappingRow().textContent).toContain(original.external_value));

  navigate(settingsPath);
  await tick();
  await providerGroupMappings.update({
    operation: 'set', expected_revision: savedMappings.revision, mappings: [{ ...original, external_value: 'another admin’s provider value' }]
  }, new AbortController().signal);
  navigate(mappingsPath);
  await afterPendingUpdates(() => expect(mappingRow().textContent).toContain('another admin’s provider value'));
  expect(get).toHaveBeenCalledTimes(2);
});

test('starts a new mappings read on return and ignores denial from the departed visit', async (): Promise<void> => {
  const departed = Promise.withResolvers<ProviderGroupMappings>();
  const get = vi.fn<ProviderGroupMappingsAdministration['get']>()
    .mockReturnValueOnce(departed.promise)
    .mockResolvedValue(savedMappings);
  const navigate = mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings: { ...mappingsAdministration(savedMappings), get },
    groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  await afterPendingUpdates(() => expect(get).toHaveBeenCalledOnce());
  navigate(settingsPath);
  await tick();
  expect(get.mock.calls[0]?.[0].aborted).toBe(true);
  navigate(mappingsPath);
  await afterPendingUpdates(() => expect(mappingRow().textContent).toContain(savedMappings.mappings[0].external_value));
  departed.reject(new HttpError(403, 'Forbidden', null));
  await tick();
  expect(document.querySelector('[role="alert"]')).toBeNull();
  expect(button('Add mapping').disabled).toBe(false);
});

test('keeps the add dialog open while saving, then preserves the fields for retry on failure', async (): Promise<void> => {
  const providerGroupMappings = mappingsAdministration(builtInMappings);
  const get = vi.spyOn(providerGroupMappings, 'get');
  const pending = Promise.withResolvers<ProviderGroupMappings>();
  const update = vi.spyOn(providerGroupMappings, 'update').mockReturnValueOnce(pending.promise);
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings, groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  await afterPendingUpdates(() => expect(button('Add mapping').disabled).toBe(false));
  const settings = element('section[aria-label="Group mapping settings"]');
  expect(settings.textContent).toContain('No mappings.');
  expect(findButton('Reset to built-in default')).toBeUndefined();
  expect(settings.querySelector('textarea')).toBeNull();

  const add = button('Add mapping');
  const dialog = await openMappingDialog(add, 'Add mapping');
  changeProviderValue(' Level 1 Support ');
  await tick();
  expect(groupField().textContent).toContain('Select a group');
  expect(button('Save mapping').disabled).toBe(true);
  await selectRegisteredGroup();

  const save = button('Save mapping');
  expect(save.disabled).toBe(false);
  save.click();
  save.click();
  await tick();
  button('Cancel').click();
  dialog.dispatchEvent(new Event('cancel', { cancelable: true }));
  await tick();
  const patch = { operation: 'set', expected_revision: builtInMappings.revision, mappings: [{ external_value: ' Level 1 Support ', group_id: registeredGroup.group_id }] };
  await afterPendingUpdates(() => expect(update).toHaveBeenCalledExactlyOnceWith(patch, expect.any(AbortSignal)));
  expect(get).toHaveBeenCalledOnce();
  expect(element(mappingDialogSelector)).toBe(dialog);
  expect(document.querySelector('dialog[role="alertdialog"][open]')).toBeNull();
  expect(settings.textContent).toContain('No mappings.');
  pending.reject(new HttpError(503, 'Service unavailable', null));

  await afterPendingUpdates(() => expect(dialog.querySelector('[role="alert"]')?.textContent).toBe('Could not confirm that your changes were saved. Try again.'));
  expect(element(mappingDialogSelector)).toBe(dialog);
  expect(providerValueField().value).toBe(' Level 1 Support ');
  expect(providerValueField().disabled).toBe(true);
  expect(groupField().textContent).toContain('Registered Team (registered-team)');
  expect(groupField().disabled).toBe(true);
  expect(document.activeElement).toBe(dialog.querySelector('[role="alert"]'));
  expect(settings.textContent).toContain('No mappings.');

  await submitMapping();
  await afterPendingUpdates(() => expect(document.activeElement).toBe(add));
  expect(document.querySelector('dialog[open]')).toBeNull();
  expect(mappingRow().textContent).toContain(' Level 1 Support ');
  expect(update).toHaveBeenCalledTimes(2);
  expect(update).toHaveBeenNthCalledWith(2, patch, expect.any(AbortSignal));
  expect(get).toHaveBeenCalledTimes(2);
});

test('blocks a stale edit after a revision conflict and publishes the latest mappings for review', async (): Promise<void> => {
  const [original] = savedMappings.mappings;
  const latest = { ...original, external_value: 'Updated by another admin' };
  const server = { ...savedMappings, revision: '3'.repeat(64), mappings: [latest] };
  const refresh = deferred<ProviderGroupMappings>();
  const service = mappingsAdministration(server);
  const get = vi.spyOn(service, 'get')
    .mockResolvedValueOnce(savedMappings)
    .mockReturnValueOnce(refresh.promise);
  const update = vi.spyOn(service, 'update');
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings: { get, update }, groups: { list: () => Promise.resolve([registeredGroup]) }
  });

  await openMappingEditor();
  const dialog = element<HTMLDialogElement>(mappingDialogSelector);
  changeProviderValue('Stale edit');
  await tick();
  await submitMapping();
  await afterPendingUpdates(() => expect(get).toHaveBeenNthCalledWith(2, expect.any(AbortSignal)));
  expect(update).toHaveBeenCalledExactlyOnceWith({
    operation: 'set', expected_revision: savedMappings.revision, mappings: [{ ...original, external_value: 'Stale edit' }]
  }, expect.any(AbortSignal));
  expect(element(mappingDialogSelector)).toBe(dialog);
  expect(mappingRow().textContent).toContain(original.external_value);
  expect(document.activeElement).toBe(dialog.querySelector('[role="status"]'));
  const guard = beforeNavigate.mock.lastCall?.[0];
  if (!guard) throw new Error('Missing navigation guard');
  const switchSection = navigation(mappingsPath, settingsPath, 'popstate');
  guard(switchSection);
  expect(switchSection.cancel).toHaveBeenCalledOnce();
  const unload = navigation(mappingsPath, null, 'leave');
  guard(unload);
  expect(unload.cancel).toHaveBeenCalledOnce();

  refresh.resolve(server);
  await afterPendingUpdates(() => expect(dialog.querySelector('[role="alert"]')?.textContent).toBe(
    'Group mappings changed while this dialog was open. Close it and review the latest mappings.'
  ));
  expect(mappingRow().textContent).toContain(latest.external_value);
  expect(element(mappingDialogSelector)).toBe(dialog);
  expect(button('Save mapping').disabled).toBe(true);
  expect(update).toHaveBeenCalledOnce();

  button('Cancel').click();
  await tick();
  expect(document.querySelector(mappingDialogSelector)).toBeNull();
  await openMappingEditor();
  expect(providerValueField().value).toBe(latest.external_value);
  changeProviderValue('Reviewed edit');
  await tick();
  await submitMapping();
  await afterPendingUpdates(() => expect(mappingRow().textContent).toContain('Reviewed edit'));
  expect(update).toHaveBeenNthCalledWith(2, {
    operation: 'set', expected_revision: server.revision, mappings: [{ ...latest, external_value: 'Reviewed edit' }]
  }, expect.any(AbortSignal));
});

test.each([409, 503])('refreshes newly registered targets after a conflicting save with HTTP %i', async (status): Promise<void> => {
  const added = { ...registeredGroup, instance_id: 'b'.repeat(32), group_id: 'new-team', label: 'New Team' };
  const sibling = { external_value: 'New provider value', group_id: added.group_id };
  const latest = { ...savedMappings, revision: '3'.repeat(64), mappings: [...savedMappings.mappings, sibling] };
  const providerGroupMappings = mappingsAdministration(latest);
  vi.spyOn(providerGroupMappings, 'get').mockResolvedValueOnce(savedMappings);
  const update = vi.spyOn(providerGroupMappings, 'update').mockRejectedValueOnce(new HttpError(status, 'Save failed', null));
  const list = vi.fn<GroupCatalogue['list']>()
    .mockResolvedValueOnce([registeredGroup])
    .mockResolvedValue([registeredGroup, added]);
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, { providerGroupMappings, groups: { list } });

  await openMappingEditor();
  changeProviderValue('Stale edit');
  await tick();
  await submitMapping();
  if (status === 503) {
    await afterPendingUpdates(() => expect(document.body.textContent).toContain('Could not confirm'));
    await submitMapping();
  }
  await afterPendingUpdates(() => expect(mappingRow(2).textContent).toContain('New Team (new-team)'));
  expect(button('Save mapping').disabled).toBe(true);
  expect(update).toHaveBeenCalledOnce();
  button('Cancel').click();
  await tick();

  await openMappingEditor();
  changeProviderValue('Reviewed edit');
  await tick();
  await submitMapping();
  await afterPendingUpdates(() => expect(mappingRow().textContent).toContain('Reviewed edit'));
  expect(update).toHaveBeenNthCalledWith(2, {
    operation: 'set', expected_revision: latest.revision,
    mappings: [{ ...savedMappings.mappings[0], external_value: 'Reviewed edit' }, sibling]
  }, expect.any(AbortSignal));
});

test('removes mapping controls when the conflict reload denies access', async (): Promise<void> => {
  const providerGroupMappings = mappingsAdministration(builtInMappings);
  vi.spyOn(providerGroupMappings, 'get')
    .mockResolvedValueOnce(savedMappings)
    .mockRejectedValueOnce(new HttpError(403, 'Forbidden', null));
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings, groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  await openMappingEditor();
  changeProviderValue('Stale edit');
  await tick();
  await submitMapping();
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('You do not have permission'));
  expect(document.querySelector(mappingDialogSelector)).toBeNull();
  expect(document.body.textContent).not.toContain('Try again');
  expect(document.body.textContent).not.toContain('Add mapping');
});

test('discards the stale dialog and offers a safe retry when conflict recovery fails', async (): Promise<void> => {
  const providerGroupMappings = mappingsAdministration(builtInMappings);
  vi.spyOn(providerGroupMappings, 'get')
    .mockResolvedValueOnce(savedMappings)
    .mockRejectedValueOnce(new HttpError(503, 'Unavailable', null));
  const update = vi.spyOn(providerGroupMappings, 'update');
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings, groups: { list: () => Promise.resolve([registeredGroup]) }
  });
  await openMappingEditor();
  changeProviderValue('Stale edit');
  await tick();
  await submitMapping();
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Try again to load and review'));
  expect(document.querySelector(mappingDialogSelector)).toBeNull();
  expect(document.body.textContent).not.toContain(savedMappings.mappings[0].external_value);
  button('Try again').click();
  await afterPendingUpdates(() => expect(button('Add mapping').disabled).toBe(false));
  expect(document.body.textContent).toContain('No mappings.');
  expect(update).toHaveBeenCalledOnce();
});

test('completes a retry without a second write when read-back finds the requested override', async (): Promise<void> => {
  const value = 'Already persisted';
  const [original] = savedMappings.mappings;
  const persisted = { ...savedMappings, revision: '4'.repeat(64), mappings: [{ ...original, external_value: value }] };
  const get = vi.fn<ProviderGroupMappingsAdministration['get']>()
    .mockResolvedValueOnce(savedMappings)
    .mockResolvedValue(persisted);
  const update = vi.fn<ProviderGroupMappingsAdministration['update']>().mockRejectedValue(new HttpError(503, 'Service unavailable', null));
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings: { get, update }, groups: { list: () => Promise.resolve([registeredGroup]) }
  });

  const edit = await openMappingEditor();
  changeProviderValue(value);
  await tick();
  await submitMapping();
  const dialog = element<HTMLDialogElement>(mappingDialogSelector);
  await afterPendingUpdates(() => expect(dialog.querySelector('[role="alert"]')?.textContent).toBe('Could not confirm that your changes were saved. Try again.'));

  await submitMapping();
  await afterPendingUpdates(() => expect(document.activeElement).toBe(edit));
  expect(document.querySelector('dialog[open]')).toBeNull();
  expect(mappingRow().textContent).toContain(value);
  expect(get).toHaveBeenCalledTimes(2);
  expect(update).toHaveBeenCalledExactlyOnceWith({ operation: 'set', expected_revision: savedMappings.revision, mappings: persisted.mappings }, expect.any(AbortSignal));
});

test('reloads registered groups on 422 and retries the edit without changing its sibling', async (): Promise<void> => {
  const removed = { ...registeredGroup, instance_id: 'b'.repeat(32), group_id: 'removed-team', label: 'Removed Team' };
  const sibling = savedMappings.mappings[0];
  const initial = { external_value: 'Original value', group_id: removed.group_id };
  const providerGroupMappings = mappingsAdministration({ ...savedMappings, mappings: [initial, sibling] });
  const update = vi.spyOn(providerGroupMappings, 'update').mockRejectedValueOnce(new HttpError(422, 'Unprocessable Entity', { detail: [{ type: 'unregistered_group' }] }));
  const list = vi.fn<GroupCatalogue['list']>()
    .mockResolvedValueOnce([removed, registeredGroup])
    .mockRejectedValueOnce(new HttpError(503, 'Service unavailable', null))
    .mockResolvedValue([registeredGroup]);
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, { providerGroupMappings, groups: { list } });

  await openMappingEditor();
  const dialog = element<HTMLDialogElement>(mappingDialogSelector);
  const value = ' Replacement\nProvider ';
  changeProviderValue(value);
  await tick();
  await submitMapping();

  await afterPendingUpdates(() => expect(dialog.querySelector('[role="alert"]')?.textContent).toBe('The mappings were not saved. Check that each target group is registered.'));
  expect(update).toHaveBeenCalledExactlyOnceWith({
    operation: 'set', expected_revision: savedMappings.revision, mappings: [{ ...initial, external_value: value }, sibling]
  }, expect.any(AbortSignal));
  expect(element(mappingDialogSelector)).toBe(dialog);
  expect(providerValueField().value).toBe(value);
  const retryGroups = await afterPendingUpdates(() => button('Retry loading groups'));
  expect(dialog.contains(retryGroups)).toBe(true);
  retryGroups.click();
  await afterPendingUpdates(() => expect(groupField().textContent).toContain('removed-team (unavailable)'));
  expect(list).toHaveBeenCalledTimes(3);
  expect(button('Save mapping').disabled).toBe(true);
  expect(mappingRow().textContent).toContain(initial.external_value);
  expect(mappingRow(2).textContent).toContain(sibling.external_value);

  await selectRegisteredGroup();
  await submitMapping();
  await afterPendingUpdates(() => expect(document.querySelector('dialog[open]')).toBeNull());
  expect(update).toHaveBeenCalledTimes(2);
  expect(update).toHaveBeenNthCalledWith(2, {
    operation: 'set', expected_revision: savedMappings.revision, mappings: [{ external_value: value, group_id: registeredGroup.group_id }, sibling]
  }, expect.any(AbortSignal));
  expect(mappingRow().textContent).toContain(value);
  expect(mappingRow(2).textContent).toContain(sibling.external_value);
});
