import { afterEach, expect, test, vi } from 'vitest';
import { createRawSnippet, mount, tick, unmount } from 'svelte';
import { SvelteMap } from 'svelte/reactivity';
import ConnectorConfigurationForm from './ConnectorConfigurationForm.svelte';
import { goto, refreshAll } from '$app/navigation';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import type { BrowserSubmitFunction, BrowserSubmitUpdate } from '#lib/admin/operations/browser-submit.js';
import { ConnectorDetailsBrowserRoute, type ConnectorDetailBundle } from '#lib/admin/connector-details-browser-api.js';
import type { ConnectorListItem } from '#lib/admin/connectors.js';
import { ConnectorCapabilitiesRoute } from '#lib/admin/connector-capabilities-api.js';
import { ConnectorInventoryRoute } from '#lib/admin/connector-inventory-api.js';
import { HttpInstanceConfigurationRoute } from '#lib/admin/instance-configuration-api.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { serverFixture } from '#lib/admin/personal-mcp-servers/fixtures.test-support.js';
import { AddConnectorState } from './add-connector-state.svelte.js';
import DownstreamMcpPageContent from '../downstream-mcp-connectors/DownstreamMcpPageContent.svelte';
import DownstreamMcpSetupModal from '../downstream-mcp-connectors/DownstreamMcpSetupModal.svelte';
import { DownstreamMcpWorkspaceState } from '../downstream-mcp-connectors/downstream-mcp-workspace-state.svelte';
import ConnectorList from './ConnectorList.svelte';

const navigation = vi.hoisted(() => ({ path: '/admin/connectors', capability: 'tools', shallowSelection: 'b' }));
const submission = vi.hoisted(() => ({ edits: vi.fn<(mode: FormDataEntryValue | null) => void>(), update: vi.fn<BrowserSubmitUpdate>().mockResolvedValue(undefined) }));
vi.mock('$app/state', () => ({ navigating: { to: null, from: null }, page: {
  state: {},
  get url(): URL { return new URL(`${navigation.path}?connector=a&capability=${navigation.capability}`, 'https://umbod.test'); },
  get shallow(): { url: URL } { return { url: new URL(`${navigation.path}?connector=${navigation.shallowSelection}&capability=${navigation.capability}`, 'https://umbod.test') }; }
} }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), refreshAll: vi.fn(), replaceState: vi.fn() }));
vi.mock('#lib/components/feedback/index.js', () => ({ useToast: (): object => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn() }) }));
vi.mock('#lib/admin/operations/browser-submit.js', () => ({
  browserSubmit: (form: HTMLFormElement, callback?: BrowserSubmitFunction): { destroy: () => void } => {
    const submit = async (event: Event): Promise<void> => {
      event.preventDefault();
      const cleanups: Array<() => void> = [];
      const submitter = event instanceof SubmitEvent ? event.submitter : null;
      const status = submitter?.dataset.operation === 'checkConfiguration' ? 'check-valid' : 'saved';
      const formData = new FormData(form);
      const after = await callback?.({ formData, formElement: form, submitter, cancel: (): void => {}, onComplete: (cleanup): void => { cleanups.push(cleanup); } });
      submission.edits(formData.get('edits'));
      try {
        await after?.({ result: { type: 'success', status: 200, data: { status, connectorId: 'b' } }, update: submission.update });
      } finally {
        cleanups.forEach((cleanup): void => cleanup());
      }
    };
    const listener = (event: Event): void => { void submit(event); };
    form.addEventListener('submit', listener);
    return { destroy: (): void => form.removeEventListener('submit', listener) };
  }
}));

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  navigation.path = '/admin/connectors';
  navigation.capability = 'tools';
  navigation.shallowSelection = 'b';
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

function submitConfiguration(): void {
  const form = document.querySelector<HTMLFormElement>('dialog form[data-operation="configure"]');
  if (!form) throw new Error('Missing connector configuration form');
  expect(form.dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }))).toBe(false);
}


test('native guided review is local and saves only after explicit confirmation', async (): Promise<void> => {
  const onsaved = vi.fn();
  component = mount(ConnectorConfigurationForm, { target: document.body, props: {
    connector: { id: 'b', name: 'Example', configurationRevision: 'original' },
    fields: [{ name: 'workspace', label: 'Workspace', value: 'draft', inputType: 'text', required: true, unsupported: false }],
    progress: createRawSnippet<[number]>((step) => ({ render: (): string => `<span>${step()}</span>` })),
    onsaved
  } });
  await tick();
  const next = document.querySelector<HTMLButtonElement>('button[type="submit"]');
  if (!next) throw new Error('Missing native review action');
  next.click();
  await tick();
  expect(submission.update).not.toHaveBeenCalled();
  expect(document.querySelector<HTMLInputElement>('input[name="workspace"]')?.readOnly).toBe(true);
  const save = document.querySelector<HTMLButtonElement>('button[type="submit"]');
  if (!save) throw new Error('Missing native save action');
  expect(save.textContent.trim()).toBe('Save');
  save.click();
  await afterPendingUpdates(() => expect(onsaved).toHaveBeenCalledOnce());
  expect(submission.update).toHaveBeenCalledExactlyOnceWith({ reset: false, invalidateAll: true });
});

test('native saves submit directly without running the optional check', async (): Promise<void> => {
  const onsaved = vi.fn();
  component = mount(ConnectorConfigurationForm, { target: document.body, props: {
    connector: { id: 'b', name: 'Example', configurationRevision: 'original' },
    fields: [{ name: 'workspace', label: 'Workspace', value: 'draft', inputType: 'text', required: true, unsupported: false }],
    onsaved
  } });
  await tick();
  const save = document.querySelector<HTMLButtonElement>('button[type="submit"]:not([data-operation])');
  if (!save) throw new Error('Missing native save button');
  save.click();
  await afterPendingUpdates(() => expect(onsaved).toHaveBeenCalledOnce());
  expect(submission.update).toHaveBeenCalledExactlyOnceWith({ reset: false, invalidateAll: true });
});

test('an uncertain native save blocks another request until reload', async (): Promise<void> => {
  component = mount(ConnectorConfigurationForm, { target: document.body, props: {
    connector: { id: 'b', name: 'Example', configurationRevision: 'original' },
    fields: [{ name: 'workspace', label: 'Workspace', value: 'draft', inputType: 'text', required: true, unsupported: false }],
    form: { connectorId: 'b', status: 'failed', errorMessage: 'Reload the configuration.', reloadRequired: true }
  } });
  await tick();
  const save = document.querySelector<HTMLButtonElement>('button[type="submit"]:not([data-operation])');
  if (!save?.form) throw new Error('Missing native save button');
  expect(save.disabled).toBe(true);
  expect(document.body.textContent).toContain('Reload the configuration.');
  save.form.dispatchEvent(new SubmitEvent('submit', { submitter: save, bubbles: true, cancelable: true }));
  await tick();
  expect(submission.update).not.toHaveBeenCalled();
});

test('native checks do not refresh the draft or inherit another administrator’s revision', async (): Promise<void> => {
  const versions = new SvelteMap([['b', 'original']]);
  component = mount(ConnectorConfigurationForm, { target: document.body, props: {
    connector: { id: 'b', name: 'Example', get configurationRevision(): string | undefined { return versions.get('b'); } },
    fields: [{ name: 'workspace', label: 'Workspace', value: 'old', inputType: 'text', required: true, unsupported: false }]
  } });
  await tick();
  const field = document.querySelector<HTMLInputElement>('input[name="workspace"]');
  const check = document.querySelector<HTMLButtonElement>('button[data-operation="checkConfiguration"]');
  const save = document.querySelector<HTMLButtonElement>('button[type="submit"]:not([data-operation])');
  if (!field?.form || !check || !save) throw new Error('Missing native configuration controls');
  field.value = 'draft';
  field.dispatchEvent(new Event('input', { bubbles: true }));
  field.form.dispatchEvent(new SubmitEvent('submit', { submitter: check, bubbles: true, cancelable: true }));
  await afterPendingUpdates(() => expect(save.disabled).toBe(false));
  expect(submission.update).toHaveBeenCalledWith({ reset: false, invalidateAll: false });
  versions.set('b', 'newer');
  await tick();
  expect(new FormData(field.form).get('__revision')).toBe('original');
  expect(save.disabled).toBe(true);
  expect(check.disabled).toBe(true);
});

test.each([
  ['metadata', { displayName: 'Accounting' }],
  ['configuration', { endpointUrl: 'https://new.test/mcp' }],
  ['both', { displayName: 'Accounting', endpointUrl: 'https://new.test/mcp' }]
] as const)('MCP editor submits %s edits once', async (mode, edits): Promise<void> => {
  const connector = { ...serverFixture(), authorization_mode: 'shared' as const, auth_mode: 'none' as const };
  const state = new DownstreamMcpWorkspaceState();
  try {
    state.open('configure', document.body, connector);
    component = mount(DownstreamMcpSetupModal, { target: document.body, props: { state, connector } });
    await tick();
    for (const [name, value] of Object.entries(edits)) {
      const field = document.querySelector<HTMLInputElement>(`input[name="${name}"]`);
      if (!field) throw new Error(`Missing ${name}`);
      field.value = value;
      field.dispatchEvent(new Event('input', { bubbles: true }));
    }
    submitConfiguration();
    await afterPendingUpdates(() => expect(submission.update).toHaveBeenCalledTimes(1));
    expect(submission.edits).toHaveBeenCalledExactlyOnceWith(mode);
  } finally {
    state.operations.dispose();
  }
});

test('shared handoff preserves explicit identifiers when editing the reviewed name', async (): Promise<void> => {
  const state = new DownstreamMcpWorkspaceState();
  try {
    state.beginCreate(document.body);
    state.completeSharedSetup('static_bearer', {
      endpointUrl: 'https://provider.test/mcp', displayName: 'Acme', description: 'Search projects',
      handoff: { id: crypto.randomUUID(), current: vi.fn(), toolNamePrefix: 'Project_Kit', pathSuffix: 'work-tools' }
    });
    component = mount(DownstreamMcpSetupModal, { target: document.body, props: { state } });
    await tick();
    const name = document.querySelector<HTMLInputElement>('input[name="displayName"]');
    if (!name?.form) throw new Error('Missing shared form');
    expect(name.value).toBe('Acme');
    name.value = 'My Projects';
    name.dispatchEvent(new Event('input', { bubbles: true }));
    await tick();
    expect(Object.fromEntries(new FormData(name.form))).toMatchObject({
      displayName: 'My Projects', capabilityDescription: 'Search projects', toolNamePrefix: 'Project_Kit',
      publicPath: 'work-tools', endpointUrl: 'https://provider.test/mcp', bearerToken: ''
    });
  } finally {
    state.operations.dispose();
  }
});

test('shared setup displays the destination and clears the token on header change and submission', async (): Promise<void> => {
  const state = new DownstreamMcpWorkspaceState();
  try {
    state.beginCreate(document.body);
    state.completeSharedSetup('static_bearer', {
      endpointUrl: 'https://listings.example/mcp', displayName: 'Listings', description: 'Read listings'
    });
    component = mount(DownstreamMcpSetupModal, { target: document.body, props: { state } });
    await tick();
    const token = (): HTMLInputElement => {
      const field = document.querySelector<HTMLInputElement>('input[name="bearerToken"]');
      if (!field) throw new Error('Missing token field');
      return field;
    };
    expect(document.body.textContent).toContain('https://listings.example/mcp');
    token().value = 'first';
    state.setHeaderType('basic');
    await tick();
    expect(token().value).toBe('');
    token().value = 'second';
    token().form?.dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
    expect(token().value).toBe('');
    await afterPendingUpdates(() => expect(submission.update).toHaveBeenCalledTimes(1));
  } finally {
    state.operations.dispose();
  }
});

function connector(id: string): ConnectorListItem {
  return { id, name: `Connector ${id}`, description: '', sourceLabel: 'Built-in', configureHref: `/admin/connectors/${id}/configuration`, publicationStatus: 'Draft', isConfigured: true, canPublish: true, canUnpublish: false, tools: [] };
}

function bundle(id: string): ConnectorDetailBundle {
  return {
    detail: { status: 'ready', connector: { id }, tools: [{ operationName: `${id}-tool`, label: `${id}-tool`, description: '', parameters: [], outputSchema: { status: 'not-declared' }, activationStatus: 'disabled' }] },
    promptCatalog: { prompts: [{ name: `${id}-prompt`, description: '', arguments: [], activation_status: 'disabled' }] },
    resourceCatalog: { resources: [{ kind: 'resource', name: `${id}-resource`, description: '', uri: `kb://${id}`, activationStatus: 'disabled' }] }
  };
}

function renderNative(failed = false): (connectorId: string) => void {
  const onconfigure = vi.fn<(connectorId: string) => void>();
  component = mount(ConnectorList, { target: document.body, props: { connectors: [connector('a'), connector('b')], selectedConnectorId: 'a', initialDetail: bundle('a'), initialDetailFailed: failed, onconfigure } });
  return onconfigure;
}

test('Configure closes the native menu and delegates to the selected connector’s dedicated editor', async (): Promise<void> => {
  vi.spyOn(ConnectorDetailsBrowserRoute.prototype, 'get').mockResolvedValue(bundle('b'));
  const onconfigure = renderNative();
  await vi.waitFor(() => expect(document.body.textContent).toContain('b-tool'));
  const trigger = document.querySelector<HTMLButtonElement>('button[aria-label="Open actions for Connector b"]');
  if (!trigger) throw new Error('Missing native connector actions');
  trigger.click();
  await tick();
  const configure = Array.from(document.querySelectorAll<HTMLButtonElement>('button[role="menuitem"]'))
    .find((button) => button.textContent.trim() === 'Configure');
  if (!configure) throw new Error('Missing Configure action');
  configure.click();
  await tick();
  expect(trigger.getAttribute('aria-expanded')).toBe('false');
  expect(onconfigure).toHaveBeenCalledExactlyOnceWith('b');
  expect(document.querySelector('form[data-operation="saveConfiguration"]')).toBeNull();
});

test.each([false, true])('native refreshed data for A reloads shallow-selected B without seeding A detail or failure (%s)', async (failed): Promise<void> => {
  const get = vi.spyOn(ConnectorDetailsBrowserRoute.prototype, 'get').mockResolvedValue(bundle('b'));
  for (let refresh = 0; refresh < 2; refresh += 1) {
    renderNative(failed);
    await vi.waitFor(() => expect(document.querySelector('#selected-connector-heading')?.textContent).toBe('Connector b'));
    await vi.waitFor(() => expect(document.body.textContent).toContain('b-tool'));
    expect(document.body.textContent).not.toContain('a-tool');
    expect(get).toHaveBeenLastCalledWith('b', expect.any(AbortSignal));
    expect(document.querySelector<HTMLInputElement>('form.save-tools input[name="connectorId"]')?.value).toBe('b');
    await unmount(component!);
    component = undefined;
  }
  expect(get).toHaveBeenCalledTimes(2);
  expect(goto).not.toHaveBeenCalled();
});

test.each(['tools', 'prompts', 'resources'])('native %s save reconciles in place without reset or refresh', async (capability): Promise<void> => {
  navigation.capability = capability;
  const get = vi.spyOn(ConnectorDetailsBrowserRoute.prototype, 'get').mockResolvedValue(bundle('b'));
  renderNative();
  await vi.waitFor(() => expect(document.querySelector('#selected-connector-heading')?.textContent).toBe('Connector b'));
  await vi.waitFor(() => expect(document.querySelector('form.save-tools')).not.toBeNull());
  const indicators = document.querySelector('[aria-label="Connector indicators"]');
  expect(Array.from(indicators?.querySelectorAll('dt') ?? [], (term): string => term.textContent.trim())).toEqual(['Source', 'Tools']);
  expect(document.querySelector('[aria-label="Status spotlight"]')).toBeNull();
  const form = document.querySelector<HTMLFormElement>('form.save-tools');
  expect(form).not.toBeNull();
  const toggle = document.querySelector<HTMLInputElement>('input[type="checkbox"]');
  expect(toggle).not.toBeNull();
  toggle!.click();
  await tick();
  form!.dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
  await vi.waitFor(() => expect(submission.update).toHaveBeenCalledWith({ reset: false, invalidateAll: false }));
  await tick();
  expect(document.querySelector('form.save-tools')).toBe(form);
  expect(toggle!.checked).toBe(true);
  expect(get).toHaveBeenCalledTimes(1);
  expect(refreshAll).not.toHaveBeenCalled();
  expect(goto).not.toHaveBeenCalled();
});

test('MCP refreshed data for A reloads shallow-selected B without seeding A catalogs or failure', async (): Promise<void> => {
  navigation.path = '/admin/downstream-mcp-connectors';
  navigation.capability = 'prompts';
  const first = { ...serverFixture(), connector_id: 'a', display_name: 'MCP a', authorization_mode: 'shared' as const };
  const selected = { ...first, connector_id: 'b', display_name: 'MCP b' };
  const get = vi.spyOn(ConnectorInventoryRoute.prototype, 'get').mockResolvedValue(selected);
  vi.spyOn(ConnectorCapabilitiesRoute.prototype, 'get').mockResolvedValue({
    connector_kind: 'downstream_mcp', connector_id: 'b', tools: [], tools_status: 'available', discovered_at: '2026-01-01T00:00:00Z',
    prompts: bundle('b').promptCatalog.prompts, resources: []
  });
  vi.spyOn(HttpInstanceConfigurationRoute.prototype, 'get').mockRejectedValue(new HttpError(503, 'Unavailable', null));
  for (let refresh = 0; refresh < 2; refresh += 1) {
    component = mount(DownstreamMcpPageContent, { target: document.body, props: { addConnector: new AddConnectorState(), data: {
      connectors: [first, selected], selectedConnectorId: 'a', selectedDetail: first, selectedDetailFailed: true,
      catalog: { discovered_at: '2026-01-01T00:00:00Z', tools: [] }, promptCatalog: bundle('a').promptCatalog,
      resourceCatalog: bundle('a').resourceCatalog, invocationPolicies: [{ tool_id: 'a-tool', mode: 'ask', revision: 1 }]
    } } });
    await vi.waitFor(() => expect(document.querySelector('#selected-mcp-connector-heading')?.textContent).toBe('MCP b'));
    await vi.waitFor(() => expect(document.body.textContent).toContain('b-prompt'));
    expect(document.body.textContent).not.toContain('a-prompt');
    const disclosure = Array.from(document.querySelectorAll<HTMLButtonElement>('button[aria-expanded]')).find((candidate) => candidate.textContent?.trim() === 'Technical details');
    if (!disclosure) throw new Error('Technical details disclosure is missing');
    const technicalDetails = document.getElementById(disclosure.getAttribute('aria-controls') ?? '');
    if (!technicalDetails) throw new Error('Technical details panel is missing');
    expect(disclosure.getAttribute('aria-expanded')).toBe('false');
    expect(technicalDetails.hidden).toBe(true);
    expect(technicalDetails.textContent).toContain('Endpoints');
    disclosure.click();
    await tick();
    expect(disclosure.getAttribute('aria-expanded')).toBe('true');
    expect(technicalDetails.hidden).toBe(false);
    expect(Array.from(technicalDetails.querySelectorAll('h3'), (heading): string => heading.textContent)).toEqual(['Endpoints', 'Discovery', 'Identity']);
    expect(Array.from(technicalDetails.querySelectorAll('dt'), (term): string => term.textContent)).toEqual([
      'Shared endpoint', 'Dedicated endpoint', 'Downstream endpoint',
      'Discovery detail', 'Last attempt', 'Last success', 'Connector ID', 'Tool name prefix'
    ]);
    expect(technicalDetails.querySelector('button[aria-label="Copy connector ID"]')?.parentElement?.querySelector('code')?.textContent).toBe('b');
    expect(get).toHaveBeenLastCalledWith('downstream_mcp', 'b');
    await unmount(component);
    component = undefined;
  }
  expect(get).toHaveBeenCalledTimes(2);
  expect(goto).not.toHaveBeenCalled();
});
