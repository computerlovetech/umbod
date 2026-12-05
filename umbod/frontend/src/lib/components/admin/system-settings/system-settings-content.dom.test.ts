import type { beforeNavigate as registerBeforeNavigate } from '$app/navigation';
import { flushSync, mount, tick, unmount } from 'svelte';
import { fromStore, writable } from 'svelte/store';
import { afterEach, expect, test, vi } from 'vitest';
import type { GroupCatalogue } from '#lib/admin/groups/port.js';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { FilesystemSettings } from '#lib/admin/system-settings/domain/filesystem-settings.js';
import type { FilesystemSettingsAdministration } from '#lib/admin/system-settings/filesystem-settings-port.js';
import type { PortableConnectorSettingsAdministration } from '#lib/admin/system-settings/portable-connector-settings-port.js';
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
const reportingPath = `${settingsPath}?section=agent-diagnostics`;
const mappingsPath = `${settingsPath}?section=provider-group-mappings`;
const portableConnectorsPath = `${settingsPath}?section=portable-connectors`;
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

const filesystemValue: FilesystemSettings = { require_mcp_file_deletion_approval: { value: true, source: 'built_in_default' } };

type MappingsDependencies = {
  providerGroupMappings: ProviderGroupMappingsAdministration;
  groups: Pick<GroupCatalogue, 'list'>;
  groupDirectory?: IdentityGroupDirectory;
};

const builtInMappings: ProviderGroupMappings = { mappings: [], source: 'built_in_default' };

function mountSettings(api: InMemoryAgentBehaviourApi, path: string, get: FilesystemSettingsAdministration['get'] = async () => filesystemValue, mappings: MappingsDependencies = {
  providerGroupMappings: { get: async () => builtInMappings, update: async () => builtInMappings },
  groups: { list: async () => [] }
}, portableConnectorSettings: PortableConnectorSettingsAdministration = { get: async () => ({ enabled: false }), update: async (body) => body }, filesystemEnabled?: boolean): (nextPath: string) => void {
  const current = writable(new URL(path, origin).searchParams);
  const query = fromStore(current);
  const filesystemSettings: FilesystemSettingsAdministration = { get, update: async () => filesystemValue };
  component = mount(SystemSettingsContent, {
    target: document.body,
    props: { get query(): URLSearchParams { return query.current; }, filesystemEnabled, filesystemSettings, portableConnectorSettings, ...mappings, groupDirectory: mappings.groupDirectory ?? new InMemoryIdentityDirectory(), diagnosticsConfiguration: api.configuration }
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
    route: { id: path === patternsPath ? '/admin/(agent-insights)/agent-diagnostics' : settingsPath },
    url: new URL(path, origin),
    scroll: null
  });
  const details = { from: target(from), to: to ? target(to) : null, willUnload: !to, shallow: false, complete: Promise.resolve(), cancel: vi.fn() };
  if (type === 'link') return { ...details, type, event: new PointerEvent('click') };
  if (type === 'popstate') return { ...details, type, delta: -1, event: new PopStateEvent('popstate') };
  return { ...details, type };
}

test('loads diagnostics once on first visit and preserves both drafts across sections', async (): Promise<void> => {
  const api = configuredDiagnostics();
  const get = vi.spyOn(api.configuration, 'get');
  const navigate = mountSettings(api, settingsPath);
  const toggle = 'input[aria-label="Require approval for MCP file deletion"]';
  await vi.waitFor(() => expect(element<HTMLInputElement>(toggle).checked).toBe(true));
  expect(get).not.toHaveBeenCalled();
  element<HTMLInputElement>(toggle).click();

  navigate(reportingPath);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Collect facts'));
  expect(document.querySelector(toggle)).toBeNull();
  expect(element('aside a[aria-current="location"]').textContent).toMatch(/Agent diagnostics\s*2 settings/);
  const selectedIcon = element('aside a[aria-current="location"] svg path');
  const detail = element('[aria-label="Agent diagnostics settings"]');
  expect(detail.querySelector('header h2')?.textContent).toBe('Agent diagnostics');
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

test('loads the portable connectors section on demand and saves both on and off explicitly', async (): Promise<void> => {
  const get = vi.fn<PortableConnectorSettingsAdministration['get']>().mockResolvedValue({ enabled: false });
  const update = vi.fn<PortableConnectorSettingsAdministration['update']>().mockImplementation(async (body) => body);
  const navigate = mountSettings(configuredDiagnostics(), settingsPath, undefined, undefined, { get, update });
  const link = element<HTMLAnchorElement>(`a[href="${portableConnectorsPath}"]`);
  expect(get).not.toHaveBeenCalled();

  navigate(link.getAttribute('href') ?? settingsPath);
  const toggle = await vi.waitFor(() => element<HTMLInputElement>('input[aria-label="Enable portable connector authoring"]'));
  expect(link.getAttribute('aria-current')).toBe('location');
  expect(toggle.checked).toBe(false);
  expect(document.body.textContent).toContain('on the dedicated administrator MCP endpoint');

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
    await vi.waitFor(() => expect(button('Save changes').disabled).toBe(true));
    expect(toggle.checked).toBe(enabled);
    expect(update).toHaveBeenLastCalledWith({ enabled }, expect.any(AbortSignal));
  }
  expect(update).toHaveBeenCalledTimes(2);
});

test('does not show Off while loading portable connector settings has failed', async (): Promise<void> => {
  const get = vi.fn<PortableConnectorSettingsAdministration['get']>()
    .mockRejectedValueOnce(new HttpError(503, 'Service unavailable', null))
    .mockResolvedValue({ enabled: true });
  mountSettings(configuredDiagnostics(), portableConnectorsPath, undefined, undefined, {
    get, update: async (body) => body
  });
  const selector = 'input[aria-label="Enable portable connector authoring"]';
  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain('Could not load portable connector settings.'));
  expect(document.querySelector(selector)).toBeNull();

  button('Try again').click();
  await vi.waitFor(() => expect(element<HTMLInputElement>(selector).checked).toBe(true));
});

test('retains the portable connector draft after a failed save so it can be retried or discarded', async (): Promise<void> => {
  const update = vi.fn<PortableConnectorSettingsAdministration['update']>().mockRejectedValue(new HttpError(503, 'Service unavailable', null));
  mountSettings(configuredDiagnostics(), portableConnectorsPath, undefined, undefined, {
    get: async () => ({ enabled: false }), update
  });
  const toggle = await vi.waitFor(() => element<HTMLInputElement>('input[aria-label="Enable portable connector authoring"]'));
  toggle.click();
  await tick();
  button('Save changes').click();

  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain('Could not confirm that your changes were saved.'));
  expect(toggle.checked).toBe(true);
  expect(button('Save changes').disabled).toBe(false);
  button('Discard changes').click();
  await tick();
  expect(toggle.checked).toBe(false);
});

test('opens instructions on demand and keeps the draft when the editor is closed', async (): Promise<void> => {
  const api = configuredDiagnostics();
  const publish = vi.spyOn(api.configuration, 'publish');
  mountSettings(api, reportingPath);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Collect facts'));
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
  await vi.waitFor(() => expect(document.body.textContent).toContain('No reporting settings configured.'));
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
  await vi.waitFor(() => expect(document.body.textContent).toContain('Collect facts'));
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
  await vi.waitFor(() => expect(document.body.textContent).toContain('Changes saved'));
  expect(document.body.textContent).toContain('Saved instructions');
  expect(openInstructions().value).toBe('Saved instructions');
  expect(button('Save changes').disabled).toBe(true);
  expect(findButton('Discard changes')).toBeUndefined();
});

test('confirms departure to pattern management only when reporting changes are unsaved', async (): Promise<void> => {
  const confirm = vi.fn<Window['confirm']>().mockReturnValue(false);
  vi.stubGlobal('confirm', confirm);
  mountSettings(configuredDiagnostics(), reportingPath);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Collect facts'));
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
  await vi.waitFor(() => expect(document.body.textContent).toContain('Collect facts'));
  changeInstructions('Unsaved instructions');
  await tick();
  button('Save changes').click();

  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain('Administration access is no longer available'));
  expect(document.querySelector(`textarea, a[href="${patternsPath}"], a[href="${reportingPath}"]`)).toBeNull();
  expect(document.body.textContent).not.toContain('Unsaved instructions');
  navigate(settingsPath);
  await tick();
  expect(element<HTMLInputElement>('input[aria-label="Require approval for MCP file deletion"]').checked).toBe(true);
});

test('still allows diagnostics configuration when the Filesystem API denies access', async (): Promise<void> => {
  const navigate = mountSettings(configuredDiagnostics(), settingsPath, async (): Promise<FilesystemSettings> => {
    throw new HttpError(403, 'Forbidden', null);
  });
  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain('You do not have permission'));
  expect(document.querySelector('input[type="checkbox"]')).toBeNull();

  navigate(reportingPath);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Collect facts'));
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

const registeredGroup = { group_id: 'registered-team', label: 'Registered Team', description: '', revision: 1 };
const savedMappings: ProviderGroupMappings = {
  source: 'admin_override',
  mappings: [{ external_value: ' Maintainer\nTier 2 ', group_id: registeredGroup.group_id }]
};

function mappingsAdministration(initial: ProviderGroupMappings): ProviderGroupMappingsAdministration {
  let current = initial;
  return {
    get: async (): Promise<ProviderGroupMappings> => current,
    update: async (patch): Promise<ProviderGroupMappings> => {
      current = patch.operation === 'reset' ? builtInMappings : { mappings: patch.mappings, source: 'admin_override' };
      return current;
    }
  };
}

function providerValueField(mapping = 1): HTMLTextAreaElement {
  const fieldset = [...document.querySelectorAll('fieldset')].find((candidate): boolean => candidate.querySelector('legend')?.textContent === `Mapping ${mapping}`);
  const field = [...(fieldset?.querySelectorAll('label') ?? [])].find((label): boolean => label.textContent === 'Provider value')?.control;
  if (!(field instanceof HTMLTextAreaElement)) throw new Error('Missing provider value field');
  return field;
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

function observedList(mapping = 1): HTMLElement | null {
  const id = providerValueField(mapping).getAttribute('aria-controls');
  return id ? document.getElementById(id) : null;
}

function observedOption(value: string, mapping = 1): HTMLElement {
  const option = [...(observedList(mapping)?.querySelectorAll<HTMLElement>('[role="option"]') ?? [])]
    .find((entry): boolean => entry.textContent === value);
  if (!option) throw new Error(`Missing observed provider value: ${value}`);
  return option;
}

function dismissObservedList(mapping = 1): void {
  providerValueField(mapping).dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
}

test('applies an exact observed provider value only to the selected mapping draft', async (): Promise<void> => {
  const exactValue = ' / Support\r\nTier 2 ';
  const directory = new InMemoryIdentityDirectory(observedGroups([exactValue]));
  const list = vi.spyOn(directory, 'list');
  const first = savedMappings.mappings[0];
  const second = { external_value: 'Old provider value', group_id: registeredGroup.group_id };
  const providerGroupMappings = mappingsAdministration({ ...savedMappings, mappings: [first, second] });
  const update = vi.spyOn(providerGroupMappings, 'update');
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    groupDirectory: directory, providerGroupMappings, groups: { list: async () => [registeredGroup] }
  });
  await vi.waitFor(() => expect(providerValueField(2).disabled).toBe(false));
  expect(list).not.toHaveBeenCalled();
  providerValueField(2).focus();
  const option = await vi.waitFor(() => observedOption(exactValue, 2));
  expect(observedList(2)?.textContent).toContain('Observed from logins');
  expect(option.textContent).toBe(exactValue);
  option.click();
  await tick();
  expect(observedList(2)).toBeNull();
  expect(providerValueField().value).toBe(first.external_value);
  expect(providerValueField(2).value).toBe(' / Support\nTier 2 ');
  expect(update).not.toHaveBeenCalled();
  button('Save changes').click();
  await tick();
  expect(update).not.toHaveBeenCalled();
  button('Save group mappings').click();
  await vi.waitFor(() => expect(update).toHaveBeenCalledExactlyOnceWith({
    operation: 'set', mappings: [first, { ...second, external_value: exactValue }]
  }, expect.any(AbortSignal)));
});

test('filters the observed list as the provider draft changes and ignores obsolete results', async (): Promise<void> => {
  const initial = deferred<DirectoryGroups>();
  const latest = deferred<DirectoryGroups>();
  const list = vi.fn<IdentityGroupDirectory['list']>().mockReturnValueOnce(initial.promise).mockReturnValueOnce(latest.promise);
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    groupDirectory: { list }, providerGroupMappings: mappingsAdministration(savedMappings), groups: { list: async () => [registeredGroup] }
  });
  await vi.waitFor(() => expect(providerValueField().disabled).toBe(false));
  providerValueField().focus();
  await tick();
  expect(list).toHaveBeenNthCalledWith(1, { query: '', limit: 50 });
  changeProviderValue('New');
  await vi.waitFor(() => expect(list).toHaveBeenNthCalledWith(2, { query: 'New', limit: 50 }));
  latest.resolve(observedGroups(['New exact'], true));
  await vi.waitFor(() => expect(observedOption('New exact')).toBeTruthy());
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
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    groupDirectory: { list }, providerGroupMappings: mappingsAdministration(savedMappings), groups: { list: async () => [registeredGroup] }
  });
  await vi.waitFor(() => expect(providerValueField().disabled).toBe(false));
  button('Add mapping').click();
  await tick();
  providerValueField().focus();
  await tick();
  dismissObservedList();
  await tick();
  expect(observedList()).toBeNull();
  providerValueField(2).focus();
  await vi.waitFor(() => expect(observedOption('Current', 2)).toBeTruthy());
  first.resolve(observedGroups(['Dismissed']));
  await tick();
  expect(observedList(2)?.textContent).not.toContain('Dismissed');
  observedOption('Current', 2).click();
  await tick();
  expect(providerValueField().value).toBe(savedMappings.mappings[0].external_value);
  expect(providerValueField(2).value).toBe('Current');
  expect(button('Save changes').disabled).toBe(true);
});

test.each([new AuthenticationRequiredError(), new HttpError(403, '', null)])('hides mapping controls if the observed group lookup reports lost access: %s', async (error): Promise<void> => {
  const list = vi.fn<IdentityGroupDirectory['list']>().mockRejectedValue(error);
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    groupDirectory: { list }, providerGroupMappings: mappingsAdministration(savedMappings), groups: { list: async () => [registeredGroup] }
  });
  await vi.waitFor(() => expect(providerValueField().disabled).toBe(false));
  providerValueField().focus();
  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toMatch(/sign in again|do not have permission/i));
  expect(document.querySelector('[role="listbox"]')).toBeNull();
  expect(findButton('Add mapping')).toBeUndefined();
});

test('keeps manual provider entry and confirmed save available after a directory failure', async (): Promise<void> => {
  const list = vi.fn<IdentityGroupDirectory['list']>().mockRejectedValue(new Error('Directory unavailable'));
  const providerGroupMappings = mappingsAdministration(savedMappings);
  const update = vi.spyOn(providerGroupMappings, 'update');
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    groupDirectory: { list }, providerGroupMappings, groups: { list: async () => [registeredGroup] }
  });
  await vi.waitFor(() => expect(providerValueField().disabled).toBe(false));
  providerValueField().focus();
  await vi.waitFor(() => expect(observedList()?.textContent).toMatch(/could not load/i));
  expect(providerValueField().disabled).toBe(false);
  changeProviderValue('Not observed');
  dismissObservedList();
  await tick();
  button('Save changes').click();
  await tick();
  button('Save group mappings').click();
  await vi.waitFor(() => expect(update).toHaveBeenCalledExactlyOnceWith({
    operation: 'set', mappings: [{ ...savedMappings.mappings[0], external_value: 'Not observed' }]
  }, expect.any(AbortSignal)));
});

test('warns before deleting a mapping and applies the confirmed deletion only on save', async (): Promise<void> => {
  const providerGroupMappings = mappingsAdministration(savedMappings);
  const get = vi.spyOn(providerGroupMappings, 'get');
  const update = vi.spyOn(providerGroupMappings, 'update');
  const navigate = mountSettings(configuredDiagnostics(), settingsPath, undefined, {
    providerGroupMappings, groups: { list: async () => [registeredGroup] }
  });
  const link = await vi.waitFor(() => element<HTMLAnchorElement>(`a[href="${mappingsPath}"]`));
  expect(get).not.toHaveBeenCalled();
  navigate(link.getAttribute('href') ?? settingsPath);

  await vi.waitFor(() => expect(providerValueField().value).toBe(' Maintainer\nTier 2 '));
  expect(link.getAttribute('aria-current')).toBe('location');
  const settings = element('section[aria-label="Group mapping settings"]');
  expect(settings.querySelector('header h2')?.textContent).toBe('Group mappings');
  expect(settings.textContent).toContain('Provider values grant group access only through saved mappings.');
  expect(settings.textContent).not.toMatch(/inherit|default/i);
  expect(findButton('Clear saved mappings')).toBeUndefined();
  expect(button('Add mapping').querySelector('svg[aria-hidden="true"]')).not.toBeNull();
  expect(button('Save changes').disabled).toBe(true);

  changeProviderValue('Edited value');
  await tick();
  button('Discard changes').click();
  await tick();
  expect(providerValueField().value).toBe(' Maintainer\nTier 2 ');
  expect(update).not.toHaveBeenCalled();

  const remove = element<HTMLButtonElement>('button[aria-label="Remove mapping 1"]');
  const mapping = providerValueField().closest('fieldset');
  expect(mapping?.contains(element<HTMLButtonElement>('button[role="combobox"]'))).toBe(true);
  expect(mapping?.contains(remove)).toBe(true);
  expect(remove.hasAttribute('title')).toBe(false);
  expect(remove.nextElementSibling?.getAttribute('role')).toBe('tooltip');
  expect(remove.nextElementSibling?.textContent).toBe('Remove mapping 1');
  expect(remove.textContent?.trim()).toBe('');
  expect(remove.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
  remove.click();
  await tick();
  const dialog = element<HTMLDialogElement>('dialog[role="alertdialog"][open]');
  const description = document.getElementById(dialog.getAttribute('aria-describedby') ?? '');
  expect(description?.textContent).toContain('Maintainer');
  expect(description?.textContent).toContain('Registered Team (registered-team)');
  expect(document.activeElement).toBe(button('Cancel'));
  expect(description?.textContent).toContain('may lose access to the Umbod group after you save changes');
  expect(description?.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
  expect(providerValueField().value).toBe(' Maintainer\nTier 2 ');
  expect(button('Save changes').disabled).toBe(true);

  button('Cancel').click();
  await tick();
  expect(document.querySelector('dialog')).toBeNull();
  expect(providerValueField().value).toBe(' Maintainer\nTier 2 ');
  expect(update).not.toHaveBeenCalled();

  remove.click();
  await tick();
  button('Delete mapping').click();
  await tick();
  expect(document.querySelector('dialog')).toBeNull();
  await vi.waitFor(() => expect(document.activeElement).toBe(button('Add mapping')));
  expect(settings.textContent).toContain('No mappings.');
  expect(update).not.toHaveBeenCalled();
  button('Discard changes').click();
  await tick();
  expect(providerValueField().value).toBe(' Maintainer\nTier 2 ');

  element<HTMLButtonElement>('button[aria-label="Remove mapping 1"]').click();
  await tick();
  button('Delete mapping').click();
  await tick();
  button('Save changes').click();
  await tick();
  expect(update).not.toHaveBeenCalled();
  button('Save group mappings').click();
  await vi.waitFor(() => expect(settings.textContent).toContain('No unsaved changes'));
  expect(update).toHaveBeenCalledExactlyOnceWith({ operation: 'set', mappings: [] }, expect.any(AbortSignal));
  expect(settings.textContent).toContain('No mappings.');
});

test('deletes only the selected group when mappings share a provider value', async (): Promise<void> => {
  const secondGroup = { ...registeredGroup, group_id: 'second-team', label: 'Second Team' };
  const [firstMapping] = savedMappings.mappings;
  const providerGroupMappings = mappingsAdministration({
    source: 'admin_override',
    mappings: [firstMapping, { ...firstMapping, group_id: secondGroup.group_id }]
  });
  const update = vi.spyOn(providerGroupMappings, 'update');
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings, groups: { list: async () => [registeredGroup, secondGroup] }
  });
  const remove = await vi.waitFor(() => {
    const control = element<HTMLButtonElement>('button[aria-label="Remove mapping 2"]');
    expect(control.disabled).toBe(false);
    return control;
  });
  remove.click();
  await tick();
  expect(element('dialog[open]').textContent).toContain('Second Team (second-team)');
  button('Delete mapping').click();
  await tick();
  button('Save changes').click();
  await tick();
  button('Save group mappings').click();
  await vi.waitFor(() => expect(update).toHaveBeenCalledExactlyOnceWith({ operation: 'set', mappings: [firstMapping] }, expect.any(AbortSignal)));
});

test('warns about instance-wide authorization before saving an edited mapping and keeps the draft on cancel', async (): Promise<void> => {
  const providerGroupMappings = mappingsAdministration(savedMappings);
  const update = vi.spyOn(providerGroupMappings, 'update');
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings, groups: { list: async () => [registeredGroup] }
  });
  await vi.waitFor(() => expect(providerValueField().disabled).toBe(false));
  changeProviderValue('Edited provider value');
  await tick();

  const save = button('Save changes');
  save.click();
  await tick();
  const dialog = element<HTMLDialogElement>('dialog[role="alertdialog"][open]');
  const description = document.getElementById(dialog.getAttribute('aria-describedby') ?? '');
  expect(description?.textContent).toContain('Users may gain or lose access to Umbod groups');
  expect(document.activeElement).toBe(button('Cancel'));
  expect(update).not.toHaveBeenCalled();

  button('Cancel').click();
  await tick();
  expect(document.querySelector('dialog[open]')).toBeNull();
  await vi.waitFor(() => expect(document.activeElement).toBe(save));
  expect(providerValueField().value).toBe('Edited provider value');
  expect(update).not.toHaveBeenCalled();

  save.click();
  await tick();
  element<HTMLDialogElement>('dialog[open]').dispatchEvent(new Event('cancel', { cancelable: true }));
  await tick();
  expect(document.querySelector('dialog[open]')).toBeNull();
  await vi.waitFor(() => expect(document.activeElement).toBe(save));
  expect(update).not.toHaveBeenCalled();

  save.click();
  await tick();
  button('Save group mappings').click();
  await vi.waitFor(() => expect(update).toHaveBeenCalledExactlyOnceWith({
    operation: 'set', mappings: [{ external_value: 'Edited provider value', group_id: registeredGroup.group_id }]
  }, expect.any(AbortSignal)));
  expect(document.querySelector('dialog[open]')).toBeNull();
});

test('keeps rules visible after a catalogue failure and lets an unavailable group be replaced', async (): Promise<void> => {
  const stale: ProviderGroupMappings = {
    source: 'admin_override',
    mappings: [{ external_value: 'Maintainer', group_id: 'removed-team' }]
  };
  const providerGroupMappings = mappingsAdministration(stale);
  const update = vi.spyOn(providerGroupMappings, 'update');
  const list = vi.fn<GroupCatalogue['list']>()
    .mockRejectedValueOnce(new Error('Groups unavailable'))
    .mockResolvedValue([registeredGroup]);
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, { providerGroupMappings, groups: { list } });

  await vi.waitFor(() => expect(document.body.textContent).toContain('Could not load registered groups.'));
  const selector = element<HTMLButtonElement>('button[role="combobox"]');
  expect(selector.textContent).toContain('removed-team');
  expect(selector.disabled).toBe(true);
  expect(providerValueField().disabled).toBe(true);
  expect(button('Save changes').disabled).toBe(true);

  button('Retry loading groups').click();
  await vi.waitFor(() => expect(selector.textContent).toContain('removed-team (unavailable)'));
  const editedValue = ' Support\nTier 2\nEscalation ';
  changeProviderValue(editedValue);
  await tick();
  expect(button('Save changes').disabled).toBe(true);

  selector.click();
  await tick();
  const option = [...document.querySelectorAll<HTMLElement>('[role="option"]')].find((entry): boolean => entry.textContent?.trim() === 'Registered Team (registered-team)');
  if (!option) throw new Error('Missing registered group option');
  option.click();
  await tick();
  expect(selector.textContent).toContain('Registered Team (registered-team)');
  button('Save changes').click();
  await tick();
  button('Save group mappings').click();
  await vi.waitFor(() => expect(update).toHaveBeenCalledWith({
    operation: 'set', mappings: [{ external_value: editedValue, group_id: registeredGroup.group_id }]
  }, expect.any(AbortSignal)));
  await vi.waitFor(() => expect(providerValueField().value).toBe(editedValue));
});

test('recognizes a previously unavailable target when it is registered before returning to mappings', async (): Promise<void> => {
  const list = vi.fn<GroupCatalogue['list']>().mockResolvedValueOnce([]).mockResolvedValue([registeredGroup]);
  const navigate = mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings: mappingsAdministration(savedMappings), groups: { list }
  });
  const selector = 'button[role="combobox"]';
  await vi.waitFor(() => expect(element(selector).textContent).toContain('registered-team (unavailable)'));
  navigate(settingsPath);
  await tick();
  navigate(mappingsPath);
  await vi.waitFor(() => expect(element(selector).textContent).toContain('Registered Team (registered-team)'));
  expect(list).toHaveBeenCalledTimes(2);
});

test('refreshes mappings when returning without replacing an unsaved draft', async (): Promise<void> => {
  const providerGroupMappings = mappingsAdministration(savedMappings);
  const get = vi.spyOn(providerGroupMappings, 'get');
  const navigate = mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings, groups: { list: async () => [registeredGroup] }
  });
  await vi.waitFor(() => expect(providerValueField().disabled).toBe(false));
  changeProviderValue('unsaved provider value');
  await providerGroupMappings.update({
    operation: 'set', mappings: [{ ...savedMappings.mappings[0], external_value: 'another admin’s provider value' }]
  }, new AbortController().signal);

  navigate(settingsPath);
  await tick();
  navigate(mappingsPath);
  await vi.waitFor(() => expect(providerValueField().value).toBe('unsaved provider value'));
  expect(get).toHaveBeenCalledTimes(1);

  button('Discard changes').click();
  navigate(settingsPath);
  await tick();
  navigate(mappingsPath);
  await vi.waitFor(() => expect(providerValueField().value).toBe('another admin’s provider value'));
  expect(get).toHaveBeenCalledTimes(2);
});

test('keeps an added draft when save fails and prevents duplicate requests while pending', async (): Promise<void> => {
  const providerGroupMappings = mappingsAdministration(builtInMappings);
  const pending = Promise.withResolvers<ProviderGroupMappings>();
  const update = vi.spyOn(providerGroupMappings, 'update').mockReturnValueOnce(pending.promise);
  mountSettings(configuredDiagnostics(), mappingsPath, undefined, {
    providerGroupMappings, groups: { list: async () => [registeredGroup] }
  });
  await vi.waitFor(() => expect(button('Add mapping').disabled).toBe(false));
  const settings = element('section[aria-label="Group mapping settings"]');
  expect(settings.textContent).toContain('No mappings.');
  expect(settings.textContent).not.toContain('Clear saved mappings');
  expect(settings.querySelector('textarea')).toBeNull();

  button('Add mapping').click();
  await tick();
  expect(button('Save changes').disabled).toBe(true);
  changeProviderValue(' Level 1 Support ');
  await tick();
  const selector = element<HTMLButtonElement>('button[role="combobox"]');
  expect(selector.textContent).toContain('Select a group');
  expect(button('Save changes').disabled).toBe(true);
  expect(update).not.toHaveBeenCalled();
  selector.click();
  await tick();
  element<HTMLElement>('[role="option"]:not([aria-disabled])').click();
  await tick();

  const save = button('Save changes');
  expect(save.disabled).toBe(false);
  save.click();
  await tick();
  const confirm = button('Save group mappings');
  confirm.click();
  confirm.click();
  await tick();
  expect(save.disabled).toBe(true);
  await vi.waitFor(() => expect(document.activeElement?.textContent).toBe('Saving changes…'));
  expect(update).toHaveBeenCalledTimes(1);
  pending.reject(new HttpError(503, 'Service unavailable', null));

  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain('Could not confirm that your changes were saved.'));
  expect(providerValueField().value).toBe(' Level 1 Support ');
  expect(save.disabled).toBe(false);
  save.click();
  await tick();
  button('Save group mappings').click();
  await vi.waitFor(() => expect(settings.textContent).toContain('No unsaved changes'));
  expect(update).toHaveBeenNthCalledWith(2, {
    operation: 'set', mappings: [{ external_value: ' Level 1 Support ', group_id: 'registered-team' }]
  }, expect.any(AbortSignal));
});

test('has no filesystem section and opens on group mappings when the filesystem is off', async (): Promise<void> => {
  const get = vi.fn<FilesystemSettingsAdministration['get']>(async () => filesystemValue);
  const navigate = mountSettings(configuredDiagnostics(), settingsPath, get, undefined, undefined, false);
  await vi.waitFor(() => expect(document.querySelector('[aria-label="Group mapping settings"] header h2')?.textContent).toBe('Group mappings'));

  const sidebar = element('aside[aria-label="Settings sections"]');
  expect([...sidebar.querySelectorAll('a')].map((link) => [link.querySelector('strong')?.textContent, link.getAttribute('href'), link.getAttribute('aria-current')])).toEqual([
    ['Group mappings', mappingsPath, 'location'],
    ['Agent diagnostics', reportingPath, null],
    ['Portable connectors', portableConnectorsPath, null]
  ]);
  expect(sidebar.textContent).not.toContain('Filesystem');
  expect(document.querySelector('[aria-label="Filesystem settings"]')).toBeNull();
  expect(document.querySelector('input[aria-label="Require approval for MCP file deletion"]')).toBeNull();
  expect(document.body.textContent).not.toMatch(/filesystem settings/i);

  navigate(portableConnectorsPath);
  await vi.waitFor(() => expect(document.querySelector('input[aria-label="Enable portable connector authoring"]')).not.toBeNull());
  navigate(settingsPath);
  await vi.waitFor(() => expect(document.querySelector('[aria-label="Group mapping settings"]')).not.toBeNull());
  expect(get).not.toHaveBeenCalled();
});

test('keeps Filesystem as the default section when the setting is on', async (): Promise<void> => {
  const get = vi.fn<FilesystemSettingsAdministration['get']>(async () => filesystemValue);
  mountSettings(configuredDiagnostics(), settingsPath, get, undefined, undefined, true);
  await vi.waitFor(() => expect(document.querySelector('input[aria-label="Require approval for MCP file deletion"]')).not.toBeNull());
  expect(element('aside a[aria-current="page"]').textContent).toMatch(/Filesystem\s*1 setting/);
  expect(get).toHaveBeenCalledOnce();
});
