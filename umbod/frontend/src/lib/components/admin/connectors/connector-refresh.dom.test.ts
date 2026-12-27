import { afterEach, expect, test, vi } from 'vitest';
import { mount, tick, unmount } from 'svelte';
import AddConnector from './AddConnector.svelte';
import { goto } from '$app/navigation';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import type { BrowserSubmitFunction, BrowserSubmitUpdate } from '#lib/admin/operations/browser-submit.js';
import { ConnectorCapabilitiesRoute } from '#lib/admin/connector-capabilities-api.js';
import { ConnectorInventoryRoute } from '#lib/admin/connector-inventory-api.js';
import { HttpInstanceConfigurationRoute } from '#lib/admin/instance-configuration-api.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { serverFixture } from '#lib/admin/personal-mcp-servers/fixtures.test-support.js';
import { AddConnectorState } from './add-connector-state.svelte.js';
import DownstreamMcpPageContent from '../downstream-mcp-connectors/DownstreamMcpPageContent.svelte';
import DownstreamMcpSetupModal from '../downstream-mcp-connectors/DownstreamMcpSetupModal.svelte';
import { DownstreamMcpWorkspaceState } from '../downstream-mcp-connectors/downstream-mcp-workspace-state.svelte';

const navigation = vi.hoisted(() => ({ shallowSelection: 'b' }));
const submission = vi.hoisted(() => ({ edits: vi.fn<(mode: FormDataEntryValue | null) => void>(), update: vi.fn<BrowserSubmitUpdate>().mockResolvedValue(undefined) }));
vi.mock('$app/state', () => ({ navigating: { to: null, from: null }, page: {
  state: {},
  get url(): URL { return new URL(navigation.shallowSelection ? '/admin/downstream-mcp-connectors?connector=a&capability=prompts' : '/admin/downstream-mcp-connectors', 'https://umbod.test'); },
  get shallow(): { url: URL } | undefined {
    if (!navigation.shallowSelection) return undefined;
    return { url: new URL(`https://umbod.test/admin/downstream-mcp-connectors?connector=${navigation.shallowSelection}&capability=prompts`) };
  }
} }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), refreshAll: vi.fn(), replaceState: vi.fn() }));
vi.mock('#lib/components/feedback/index.js', () => ({ useToast: (): object => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn() }) }));
vi.mock('#lib/admin/operations/browser-submit.js', () => ({
  browserSubmit: (form: HTMLFormElement, callback?: BrowserSubmitFunction): { destroy: () => void } => {
    const submit = async (event: Event): Promise<void> => {
      event.preventDefault();
      const cleanups: Array<() => void> = [];
      const submitter = event instanceof SubmitEvent ? event.submitter : null;
      const formData = new FormData(form);
      const after = await callback?.({ formData, formElement: form, submitter, cancel: (): void => {}, onComplete: (cleanup): void => { cleanups.push(cleanup); } });
      submission.edits(formData.get('edits'));
      try {
        await after?.({ result: { type: 'success', status: 200, data: { status: 'saved', connectorId: 'b' } }, update: submission.update });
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
  navigation.shallowSelection = 'b';
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

function submitConfiguration(): void {
  const form = document.querySelector<HTMLFormElement>('dialog form[data-operation="configure"]');
  if (!form) throw new Error('Missing connector configuration form');
  expect(form.dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }))).toBe(false);
}

test('empty MCP inventory enables Add, opens setup and returns to the selected type', async (): Promise<void> => {
  navigation.shallowSelection = '';
  vi.spyOn(HttpInstanceConfigurationRoute.prototype, 'get').mockRejectedValue(new HttpError(503, 'Unavailable', null));
  const addConnector = new AddConnectorState();
  const picker = mount(AddConnector, { target: document.body, props: { state: addConnector } });
  try {
    component = mount(DownstreamMcpPageContent, { target: document.body, props: { addConnector, data: {
      connectors: [], unifiedRows: [], unavailableKinds: [], selectedDetailFailed: false
    } } });
    await tick();
    const button = (label: string): HTMLButtonElement => {
      const match = Array.from(document.querySelectorAll('button')).find((item) => item.textContent.trim().startsWith(label));
      if (!match) throw new Error(`Missing ${label}`);
      return match;
    };
    expect(button('Add connector').disabled).toBe(false);
    button('Add connector').click();
    await tick();
    expect(document.querySelectorAll('dialog [aria-pressed]')).toHaveLength(2);
    button('MCP server').click();
    await tick();
    button('Next').click();
    await tick();
    expect(document.querySelector('dialog[open]')?.textContent).toContain('Enter URL manually');
    button('Back').click();
    await tick();
    expect(button('MCP server').getAttribute('aria-pressed')).toBe('true');
    expect(goto).not.toHaveBeenCalled();
  } finally {
    await unmount(picker);
  }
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

test.each([true, false])('MCP refreshed data for A reloads shallow-selected B without seeding A catalogs or failure (%s)', async (failed): Promise<void> => {
  const first = { ...serverFixture(), connector_id: 'a', display_name: 'MCP a', authorization_mode: 'shared' as const };
  const selected = { ...first, connector_id: 'b', display_name: 'MCP b' };
  const get = vi.spyOn(ConnectorInventoryRoute.prototype, 'get').mockResolvedValue(selected);
  vi.spyOn(ConnectorCapabilitiesRoute.prototype, 'get').mockResolvedValue({
    connector_kind: 'downstream_mcp', connector_id: 'b', tools: [], tools_status: 'available', discovered_at: '2026-01-01T00:00:00Z',
    prompts: [{ name: 'b-prompt', description: '', arguments: [], activation_status: 'disabled' }], resources: []
  });
  vi.spyOn(HttpInstanceConfigurationRoute.prototype, 'get').mockRejectedValue(new HttpError(503, 'Unavailable', null));
  for (let refresh = 0; refresh < 2; refresh += 1) {
    component = mount(DownstreamMcpPageContent, { target: document.body, props: { addConnector: new AddConnectorState(), data: {
      connectors: [first, selected], selectedConnectorId: 'a', selectedDetail: first, selectedDetailFailed: failed,
      catalog: { discovered_at: '2026-01-01T00:00:00Z', tools: [] }, promptCatalog: { prompts: [{ name: 'a-prompt', description: '', arguments: [], activation_status: 'disabled' }] },
      resourceCatalog: { resources: [] }, invocationPolicies: [{ tool_id: 'a-tool', mode: 'ask', revision: 1 }]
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
