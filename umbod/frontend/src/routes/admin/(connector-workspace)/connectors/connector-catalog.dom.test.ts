import { mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import { goto } from '$app/navigation';
import { ConnectorDetailsBrowserRoute } from '#lib/admin/connector-details-browser-api.js';
import type { ConnectorConfiguration } from '#lib/admin/connector-configuration.js';
import type { ConnectorConfigurationApiResponse, ConnectorListItem } from '#lib/admin/connectors.js';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import { operationState } from '#lib/admin/operations/operation-state.svelte.js';
import { nativeRow } from '#lib/admin/unified-connectors.js';
import { configuredWorkspaceSession } from '#lib/workspace/session-presentation.js';
import AddConnector from '#lib/components/admin/connectors/AddConnector.svelte';
import { AddConnectorState } from '#lib/components/admin/connectors/add-connector-state.svelte.js';
import Page from './+page.svelte';

const native = vi.hoisted(() => ({
  get: vi.fn<ConnectorConfiguration['native']['get']>(),
  replace: vi.fn<ConnectorConfiguration['native']['replace']>(),
  validate: vi.fn<ConnectorConfiguration['native']['validate']>()
}));
const navigation = vi.hoisted(() => ({ shallow: false }));
vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({ adminApi: () => ({ configuration: { native } }) }));
vi.mock(import('#lib/components/admin/connectors/add-connector-state.svelte.js'), async (original) => ({
  ...await original(), getAddConnector: () => picker
}));
vi.mock('#lib/components/feedback/index.js', () => ({ useToast: () => ({ success: vi.fn(), error: vi.fn() }) }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), beforeNavigate: vi.fn(), refreshAll: vi.fn() }));
vi.mock('$app/state', () => ({ navigating: { to: null, from: null }, page: {
  state: {},
  get url(): URL { return new URL('/admin/connectors?connector=a', window.location.origin); },
  get shallow(): { url: URL } | undefined { return navigation.shallow ? { url: new URL(window.location.href) } : undefined; }
} }));

let picker: AddConnectorState;
let add: ReturnType<typeof mount> | undefined;
let component: ReturnType<typeof mount> | undefined;
const originalLocation = window.location.href;

afterEach(async (): Promise<void> => {
  if (add) await unmount(add);
  add = undefined;
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  history.replaceState({}, '', originalLocation);
  operationState.replace(null);
  vi.resetAllMocks();
  vi.restoreAllMocks();
});

function settings(id: string, value: string): ConnectorConfigurationApiResponse {
  return {
    resource: { kind: 'native', id }, configured: true, display_name: id, description: '',
    values: { workspace: value }, configured_secrets: ['token'], available_actions: ['validate', 'save'], revision: id.repeat(64),
    schema: { type: 'object', additionalProperties: false, required: ['workspace'], properties: {
      workspace: { type: 'string', title: 'Workspace', writeOnly: false },
      token: { type: 'string', title: 'Token', writeOnly: true }
    } }
  };
}

function button(label: string): HTMLButtonElement {
  const match = Array.from(document.querySelectorAll('button')).find((item) => (item.getAttribute('aria-label') ?? item.textContent.trim()) === label);
  if (!match) throw new Error(`Missing ${label}`);
  return match;
}

async function render(id: string, setup?: Partial<ConnectorListItem>): Promise<void> {
  picker = new AddConnectorState();
  navigation.shallow = id === 'b';
  history.replaceState({}, '', '/admin/connectors?connector=' + id);
  const connectors = ['a', 'b'].map((key): ConnectorListItem => ({
    id: key, name: key, description: '', sourceLabel: 'Built-in', configureHref: '', publicationStatus: 'Published',
    isConfigured: true, canPublish: false, canUnpublish: false, tools: []
  }));
  if (setup) connectors.push({ ...connectors[0], id: 'c', name: 'New', isConfigured: false, publicationStatus: 'Unconfigured', ...setup });
  vi.spyOn(ConnectorDetailsBrowserRoute.prototype, 'get').mockResolvedValue({
    detail: { status: 'ready', connector: { id }, tools: [] }, promptCatalog: { prompts: [] }, resourceCatalog: { resources: [] }
  });
  component = mount(Page, { target: document.body, props: { data: {
    accountIdentity: { kind: 'hidden' }, sessionPresentation: configuredWorkspaceSession,
    status: 'ready', connectors, selectedConnectorId: 'a', selectedDetail: { status: 'ready', connector: { id: 'a' }, tools: [] },
    unifiedRows: connectors.filter((item) => item.isConfigured).map(nativeRow), unavailableKinds: [], nativeAvailable: true,
    selectedPromptCatalog: { prompts: [] }, selectedResourceCatalog: { resources: [] }, invocationPolicies: []
  } } });
  await tick();
  await vi.waitFor(() => expect(document.querySelector('#selected-connector-heading')?.textContent).toBe(id));
  expect(native.get).not.toHaveBeenCalled();
}

async function configure(id: string): Promise<void> {
  button('Open actions for ' + id).click();
  await tick();
  button('Configure').click();
  await tick();
}

test.each(['a', 'b'])('Configure reads and saves only the current selection %s with its revision', async (id): Promise<void> => {
  await render(id);
  native.get.mockResolvedValueOnce(settings(id, 'saved')).mockResolvedValueOnce(settings(id, 'fresh'));
  native.replace.mockResolvedValue(undefined);
  await configure(id);
  await vi.waitFor(() => expect(document.querySelectorAll('dialog form')).toHaveLength(1));
  expect(native.get).toHaveBeenCalledExactlyOnceWith(id, expect.any(AbortSignal));
  expect(goto).not.toHaveBeenCalled();
  expect(button('Check configuration').disabled).toBe(false);
  expect(document.querySelector<HTMLInputElement>('input[name="token"]')?.value).toBe('');
  const input = document.querySelector<HTMLInputElement>('input[name="workspace"]');
  if (!input) throw new Error('Missing workspace field');
  expect(input.value).toBe('saved');
  input.value = 'discarded';
  input.dispatchEvent(new Event('input', { bubbles: true }));
  button('Close').click();
  await tick();
  await configure(id);
  await vi.waitFor(() => expect(document.querySelector<HTMLInputElement>('input[name="workspace"]')?.value).toBe('fresh'));
  expect(native.get).toHaveBeenCalledTimes(2);
  button('Save configuration').click();
  await vi.waitFor(() => expect(native.replace).toHaveBeenCalledExactlyOnceWith(id, {
    configuration: { workspace: 'fresh' }, expected_revision: id.repeat(64)
  }));
  expect(native.validate).not.toHaveBeenCalled();
});

test.each([new AuthenticationRequiredError(), new HttpError(403, 'Denied', {}), new HttpError(503, 'Unavailable', {})])(
  'unavailable configuration shows no form and preserves capability detail: %s', async (error): Promise<void> => {
    await render('a');
    const heading = document.querySelector('#selected-connector-heading');
    native.get.mockRejectedValueOnce(error).mockResolvedValueOnce(settings('a', 'saved'));
    await configure('a');
    await vi.waitFor(() => expect(document.querySelector('dialog [role="alert"]')).not.toBeNull());
    expect(document.querySelector('dialog form')).toBeNull();
    button('Close').click();
    await tick();
    expect(document.querySelector('#selected-connector-heading')).toBe(heading);
    await configure('a');
    await vi.waitFor(() => expect(document.querySelector('dialog form')).not.toBeNull());
    expect(native.get).toHaveBeenCalledTimes(2);
  }
);

function chooseSetup(): void {
  const option = document.querySelector<HTMLButtonElement>('[aria-label="Available connectors"] button');
  if (!option) throw new Error('Missing Add option');
  option.click();
}

async function startSetup(): Promise<void> {
  add = mount(AddConnector, { target: document.body, props: { state: picker } });
  await tick();
  button('Add connector').click();
  await tick();
  const choice = Array.from(document.querySelectorAll('button')).find((item) => item.textContent.trim().startsWith('Native connector'));
  if (!choice) throw new Error('Missing native connector option');
  choice.click();
  await tick();
  button('Next').click();
  await tick();
  chooseSetup();
  await tick();
}

test.each(['Back', 'Close'])('late Add response after %s cannot navigate away from Configure', async (cancel): Promise<void> => {
  await render('b', {});
  const heading = document.querySelector('#selected-connector-heading');
  const pending = Promise.withResolvers<ConnectorConfigurationApiResponse>();
  native.get.mockReturnValueOnce(pending.promise).mockResolvedValueOnce(settings('b', 'current'));
  await startSetup();
  expect(native.get).toHaveBeenCalledExactlyOnceWith('c', expect.any(AbortSignal));
  button(cancel).click();
  await tick();
  expect(native.get.mock.calls[0][1]?.aborted).toBe(true);
  if (cancel === 'Back') {
    expect(document.querySelector('[aria-label="Available connectors"]')).not.toBeNull();
    button('Close').click();
    await tick();
  }
  await configure('b');
  await vi.waitFor(() => expect(document.querySelector<HTMLInputElement>('dialog input[name="workspace"]')?.value).toBe('current'));
  pending.resolve(settings('c', 'stale'));
  await pending.promise;
  await tick();
  expect(goto).not.toHaveBeenCalled();
  expect(window.location.search).toBe('?connector=b');
  expect(document.querySelector('#selected-connector-heading')).toBe(heading);
  expect(document.querySelector<HTMLInputElement>('dialog input[name="connectorId"]')?.value).toBe('b');
  expect(document.querySelector<HTMLInputElement>('dialog input[name="workspace"]')?.value).toBe('current');
});

test('Add reuses a direct setup selection without another read', async (): Promise<void> => {
  await render('a', {
    configurationRevision: 'c'.repeat(64),
    configurationFields: [{ name: 'workspace', label: 'Workspace', value: '', inputType: 'text', required: true, unsupported: false }]
  });
  await startSetup();
  expect(document.querySelector<HTMLInputElement>('input[name="workspace"]')?.required).toBe(true);
  expect(document.querySelector<HTMLInputElement>('input[name="__revision"]')?.value).toBe('c'.repeat(64));
  expect(native.get).not.toHaveBeenCalled();
  expect(goto).not.toHaveBeenCalled();
});

test('Add retries failed reads and saves the reviewed settings under the setup owner', async (): Promise<void> => {
  await render('a', {});
  native.get.mockRejectedValueOnce(new HttpError(503, 'Unavailable', {})).mockResolvedValueOnce(settings('c', 'new'));
  native.replace.mockRejectedValueOnce(new HttpError(422, 'Invalid', {})).mockResolvedValueOnce(undefined);
  await startSetup();
  await vi.waitFor(() => expect(document.querySelector('dialog [role="alert"]')).not.toBeNull());
  button('Back').click();
  await tick();
  chooseSetup();
  await vi.waitFor(() => expect(document.querySelector<HTMLInputElement>('input[name="workspace"]')?.required).toBe(true));
  expect(native.get).toHaveBeenCalledTimes(2);
  button('Next').click();
  await tick();
  button('Save').click();
  await vi.waitFor(() => expect(document.querySelector('dialog')?.textContent).toContain('Check the settings and credentials'));
  expect(native.replace).toHaveBeenCalledExactlyOnceWith('c', { configuration: { workspace: 'new' }, expected_revision: 'c'.repeat(64) });
  button('Next').click();
  await tick();
  button('Save').click();
  await vi.waitFor(() => expect(document.querySelector('dialog')).toBeNull());
  expect(native.replace).toHaveBeenCalledTimes(2);
});

test('closing or leaving while loading aborts each read and ignores late responses', async (): Promise<void> => {
  await render('a');
  const pending = Promise.withResolvers<ConnectorConfigurationApiResponse>();
  native.get.mockReturnValue(pending.promise);
  await configure('a');
  expect(document.querySelector('dialog [role="status"]')?.textContent).toContain('Loading');
  expect(document.querySelector('dialog [role="alert"]')).toBeNull();
  button('Close').click();
  await tick();
  expect(native.get.mock.calls[0][1]?.aborted).toBe(true);
  await configure('a');
  if (!component) throw new Error('Missing workspace');
  await unmount(component);
  component = undefined;
  expect(native.get.mock.calls[1][1]?.aborted).toBe(true);
  pending.resolve(settings('a', 'stale'));
  await pending.promise;
  await tick();
  expect(document.querySelector('dialog')).toBeNull();
});
