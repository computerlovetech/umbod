import { mount, tick, unmount } from 'svelte';
import { SvelteURL } from 'svelte/reactivity';
import { afterEach, expect, test, vi } from 'vitest';
import type { ConnectorConfigurationCheckResult } from '#lib/admin/connectors.js';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { PortableConnectorRuntime, PortableConnectorTools, PortableToolActivationBatchResponse } from '#lib/admin/portable-connectors/domain/schemas.js';
import { submittedConnector, unconfiguredConnector } from '#lib/admin/portable-connectors/fixtures.test-support.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { portableRow } from '#lib/admin/unified-connectors.js';
import { AddConnectorState } from '../connectors/add-connector-state.svelte.js';
import DownstreamMcpWorkspace from '../downstream-mcp-connectors/DownstreamMcpWorkspace.svelte';
import { DownstreamMcpWorkspaceState } from '../downstream-mcp-connectors/downstream-mcp-workspace-state.svelte.js';
import PortableConnectorWorkspace from './PortableConnectorWorkspace.svelte';
import { PortableConnectorConfigurationSelection } from './portable-connector-workspace-state.svelte.js';

const navigation = vi.hoisted(() => ({ url: undefined as URL | undefined }));
const overrideApi = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('#lib/admin/capability-descriptions-browser-api.js', () => ({
  CapabilityDescriptionsBrowserRoute: class {
    get = overrideApi.get;
  }
}));
vi.mock('$app/state', () => ({ page: { get url(): URL | undefined { return navigation.url; } } }));
vi.mock('$app/navigation', () => ({
  refreshAll: vi.fn(),
  goto: async (target: URL): Promise<void> => {
    if (navigation.url) navigation.url.search = target.search;
  }
}));
vi.mock('#lib/components/feedback/index.js', () => ({ useToast: (): object => ({ error: vi.fn() }) }));

const selected = portableRow(submittedConnector);
const second = { ...selected, id: 'second', name: 'Second portable connector' };
const toolsResponse: PortableConnectorTools = {
  status: 'available',
  tools: [{ operation_name: 'lookup_record', description: 'Find a record.', input_schema: { properties: { record: { type: 'string' } }, required: ['record'] } }]
};

const inactiveRuntime: PortableConnectorRuntime = { supported: false, published: false, ready: false, diagnostic: 'unsupported_deployment', can_publish: false, tools: [] };
const stagedTool = { operation_name: 'lookup_record', enabled: false, can_enable: true, invocation_mode: 'direct', policy_revision: 0 } as const;
const stagedRuntime: PortableConnectorRuntime = {
  supported: true, published: false, ready: false, diagnostic: 'unchecked', can_publish: true,
  tools: [stagedTool]
};

type OptionalApi = Pick<PortableConnectors, 'getRuntime' | 'setPublication' | 'saveToolSettings' | 'checkConfiguration' | 'replaceConfiguration'>;

function acknowledgment(runtime: PortableConnectorRuntime): PortableToolActivationBatchResponse {
  return { connector_id: selected.id, tools: runtime.tools.map((tool) => ({ tool_id: tool.operation_name, activation_status: tool.enabled ? 'enabled' : 'disabled', invocation_mode: tool.invocation_mode, policy_revision: tool.policy_revision })) };
}

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
});

function show(
  getTools: PortableConnectors['getTools'],
  capability: 'tools' | 'prompts' | 'resources' | 'configuration' = 'tools',
  apiOverrides: Partial<OptionalApi> = {},
  connector = selected
): {
  url: SvelteURL;
  getConfiguration: ReturnType<typeof vi.fn<PortableConnectors['getConfiguration']>>;
  navigate: ReturnType<typeof vi.fn<(href: string) => Promise<void>>>;
  configurationSelection: PortableConnectorConfigurationSelection;
} {
  const url = new SvelteURL(`https://umbod.test/admin/portable-connectors?connector=${connector.id}`);
  if (capability !== 'configuration') url.searchParams.set('capability', capability);
  navigation.url = url;
  const getConfiguration = vi.fn<PortableConnectors['getConfiguration']>().mockResolvedValue(unconfiguredConnector);
  const replaceConfiguration: PortableConnectors['replaceConfiguration'] = async (_id, { configuration }) => ({
    ...unconfiguredConnector, connector: { ...submittedConnector, configured: true }, configuration
  });
  const navigate = vi.fn<(href: string) => Promise<void>>().mockResolvedValue(undefined);
  const configurationSelection = new PortableConnectorConfigurationSelection();
  component = mount(PortableConnectorWorkspace, {
    target: document.body,
    props: {
      addConnector: new AddConnectorState(),
      configurationSelection,
      api: {
        getTools, getConfiguration, list: async () => ({ connectors: [submittedConnector] }), replaceConfiguration,
        getRuntime: async () => inactiveRuntime,
        setPublication: async () => { throw new Error('Unexpected publication write'); },
        saveToolSettings: async () => { throw new Error('Unexpected tool settings write'); },
        checkConfiguration: async () => { throw new Error('Unexpected configuration check'); },
        ...apiOverrides
      },
      data: {
        connectors: [selected, second], selected: connector, nativeAvailable: false, unavailableKinds: [],
        unifiedRows: [selected, second, { kind: 'openapi', id: 'other', name: 'Other connector', status: 'Draft' }]
      },
      navigate
    }
  });
  return { url, getConfiguration, navigate, configurationSelection };
}

function element<ElementType extends Element>(selector: string): ElementType {
  const match = document.querySelector<ElementType>(selector);
  if (!match) throw new Error(`Missing element: ${selector}`);
  return match;
}

test('a Portable connector keeps its sidebar label when opened from the MCP workspace', async (): Promise<void> => {
  navigation.url = new SvelteURL('https://umbod.test/admin/downstream-mcp-connectors');
  const state = new DownstreamMcpWorkspaceState();
  component = mount(DownstreamMcpWorkspace, {
    target: document.body,
    props: { connectors: [], state, unifiedRows: [selected] }
  });
  const peer = element<HTMLAnchorElement>('ul[aria-label="Connectors"] a');
  expect(new URL(peer.href, navigation.url).searchParams.get('connector')).toBe(selected.id);
  const peerLabel = peer.textContent?.replace(/\s+/g, ' ').trim();
  await unmount(component);
  component = undefined;
  state.operations.dispose();

  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValue({ ...stagedRuntime, published: true });
  show(async () => toolsResponse, 'tools', { getRuntime });
  const detail = element('article[aria-labelledby]');
  await vi.waitFor(() => expect(detail.textContent).toContain('Published'));
  const local = element('ul[aria-label="Connectors"] [aria-pressed="true"]');
  expect(local.textContent?.replace(/\s+/g, ' ').trim()).toBe(peerLabel);
});

test('a Tools deep link loads declarations without configuration and keeps the tab when switching connectors', async (): Promise<void> => {
  const pending = Promise.withResolvers<PortableConnectorTools>();
  const getTools = vi.fn<PortableConnectors['getTools']>().mockReturnValue(pending.promise);
  const { getConfiguration, navigate } = show(getTools);
  expect(document.body.textContent).toContain('Loading tools');
  expect(getConfiguration).not.toHaveBeenCalled();
  expect(element('a[href*="access/permissions/connectors"]').textContent).toBe('Manage access');
  expect(element('a[href*="openapi-connectors"]').getAttribute('href')).toBe('/admin/openapi-connectors?connector=other&capability=tools');
  await vi.waitFor(() => expect(getTools).toHaveBeenCalledExactlyOnceWith(selected.id, expect.any(AbortSignal)));
  expect(getConfiguration).not.toHaveBeenCalled();

  pending.resolve(toolsResponse);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Find a record.'));
  expect(element('h4').textContent).toBe('lookup_record');
  element<HTMLButtonElement>('button[aria-label="Toggle parameter schema details"]').click();
  await tick();
  const schemaButton = Array.from(document.querySelectorAll('button')).find((button) => button.textContent.trim() === 'Full input schema');
  if (!schemaButton) throw new Error('Missing input schema disclosure.');
  schemaButton.click();
  await tick();
  const rawSchema = element<HTMLTextAreaElement>('textarea[aria-label="Full input schema (read-only)"]');
  expect(rawSchema.closest('[hidden]')).toBeNull();
  expect(rawSchema.readOnly).toBe(true);
  expect(JSON.parse(rawSchema.value)).toEqual({ properties: { record: { type: 'string' } }, required: ['record'] });
  expect(document.querySelector('form, input[type="checkbox"]')).toBeNull();
  expect(document.body.textContent).not.toMatch(/Invoke|Activate|No output schema/);
  expect(element('[aria-label="Connector capabilities"] [aria-current="page"]').textContent?.trim()).toBe('Tools 1');
  expect(button('Publish')).toBeUndefined();
  expect(activationToggle()).toBeNull();

  const secondButton = Array.from(document.querySelectorAll('button')).find((button) => button.textContent.includes(second.name));
  if (!secondButton) throw new Error('Missing portable connector selection.');
  secondButton.click();
  expect(navigate).toHaveBeenCalledExactlyOnceWith('/admin/portable-connectors?connector=second&capability=tools');
});

function capabilityLink(capability: 'tools' | 'prompts' | 'resources'): HTMLAnchorElement {
  return element<HTMLAnchorElement>(`[aria-label="Connector capabilities"] a[href*="capability=${capability}"]`);
}

test('empty capability tabs preserve the tool count, filters and staged settings without refetching', async (): Promise<void> => {
  const getTools = vi.fn<PortableConnectors['getTools']>().mockResolvedValue(toolsResponse);
  const { url, navigate } = show(getTools, 'prompts', { getRuntime: async () => stagedRuntime });
  await vi.waitFor(() => expect(capabilityLink('tools').querySelector('strong')?.textContent).toBe('1'));
  expect(capabilityLink('prompts').getAttribute('aria-current')).toBe('page');
  expect(capabilityLink('prompts').querySelector('strong')?.textContent).toBe('0');
  expect(document.body.textContent).toContain('Portable connectors do not support prompts.');
  expect(button('Save tools')).toBeUndefined();

  capabilityLink('tools').click();
  await vi.waitFor(() => expect(activationToggle()?.checked).toBe(false));
  const search = element<HTMLInputElement>('input[type="search"]');
  search.value = 'FIND A RECORD';
  search.dispatchEvent(new Event('input', { bubbles: true }));
  flipActivation();
  await vi.waitFor(() => expect(button('Save tools')?.disabled).toBe(false));

  capabilityLink('resources').click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Portable connectors do not support resources.'));
  expect(capabilityLink('resources').querySelector('strong')?.textContent).toBe('0');
  expect(url.searchParams.get('capability')).toBe('resources');
  expect(button('Save tools')).toBeUndefined();
  const secondButton = Array.from(document.querySelectorAll('button')).find((item) => item.textContent.includes(second.name));
  if (!secondButton) throw new Error('Missing second portable connector.');
  secondButton.click();
  expect(navigate).toHaveBeenCalledExactlyOnceWith('/admin/portable-connectors?connector=second&capability=resources');

  capabilityLink('tools').click();
  await vi.waitFor(() => expect(activationToggle()?.checked).toBe(true));
  expect(element<HTMLInputElement>('input[type="search"]').value).toBe('FIND A RECORD');
  expect(button('Save tools')?.disabled).toBe(false);
  expect(getTools).toHaveBeenCalledTimes(1);
});

test('paginates portable tools and resets the page when search changes', async (): Promise<void> => {
  const tools = Array.from({ length: 21 }, (_, index) => ({
    operation_name: `tool_${index + 1}`, description: `Description ${index + 1}`, input_schema: {}
  }));
  show(async () => ({ status: 'available', tools }));
  await vi.waitFor(() => expect(document.querySelectorAll('h4')).toHaveLength(20));
  expect(document.body.textContent).toContain('Showing tools 1–20 of 21 matches');
  press('Next');
  await vi.waitFor(() => expect(element('h4').textContent).toBe('tool_21'));
  expect(document.querySelectorAll('h4')).toHaveLength(1);
  expect(document.body.textContent).toContain('Showing tools 21 of 21 matches');
  const search = element<HTMLInputElement>('input[type="search"]');
  search.value = 'description 20';
  search.dispatchEvent(new Event('input', { bubbles: true }));
  await vi.waitFor(() => expect(element('h4').textContent).toBe('tool_20'));
  expect(document.body.textContent).toContain('Showing 1 of 21 tools');
});

test('searches legacy tool keys without inventing declarations', async (): Promise<void> => {
  show(async () => ({ status: 'keys_only', tool_keys: ['lookup_record', 'list_records', 'lookup_record'] }));
  await vi.waitFor(() => expect(document.body.textContent).toContain('Showing 2 of 2 tools'));
  const search = element<HTMLInputElement>('input[type="search"]');
  search.value = 'lookup';
  search.dispatchEvent(new Event('input', { bubbles: true }));
  await vi.waitFor(() => expect(document.body.textContent).toContain('Showing 1 of 2 tools'));
  expect(element('li code').textContent).toBe('lookup_record');
  expect(document.querySelector('h4')).toBeNull();
});

async function openActions(connector = selected): Promise<void> {
  await tick();
  press(`Open actions for ${connector.name}`);
  await tick();
  expect(element('[role="menu"]').getAttribute('aria-label')).toBe(`Open actions for ${connector.name}`);
}

async function openConfiguration(connector = selected): Promise<void> {
  await openActions(connector);
  press('Configure');
  await vi.waitFor(() => expect(document.querySelector('dialog[open] form')).not.toBeNull());
}

test('the Configure action preserves the tools inventory and keeps the draft when the dialog is reopened', async (): Promise<void> => {
  const getTools = vi.fn<PortableConnectors['getTools']>().mockResolvedValue(toolsResponse);
  const { url, getConfiguration } = show(getTools, 'configuration');
  await vi.waitFor(() => expect(document.body.textContent).toContain('Find a record.'));
  expect(getConfiguration).not.toHaveBeenCalled();
  expect(document.querySelector('form')).toBeNull();

  await openConfiguration();
  const heading = element('dialog[open] h2');
  expect(heading.textContent).toBe('Configure connector');
  expect(document.activeElement).toBe(heading);
  expect(button('Check configuration')).toBeUndefined();
  const workspace = element<HTMLInputElement>('dialog input[name="workspace"]');
  workspace.value = 'Unsaved workspace';
  workspace.dispatchEvent(new Event('input', { bubbles: true }));
  press('Close');
  await vi.waitFor(() => expect(document.querySelector('dialog')).toBeNull());
  expect(document.activeElement).toBe(button(`Open actions for ${selected.name}`));
  expect(url.searchParams.has('capability')).toBe(false);

  await openConfiguration();
  expect(element<HTMLInputElement>('dialog input[name="workspace"]').value).toBe('Unsaved workspace');
  expect(getConfiguration).toHaveBeenCalledTimes(1);
  expect(getTools).toHaveBeenCalledTimes(1);
});

test('leaving a connector clears its configuration dialog and aborts its check', async (): Promise<void> => {
  const pending = Promise.withResolvers<ConnectorConfigurationCheckResult>();
  const checkConfiguration = vi.fn<PortableConnectors['checkConfiguration']>().mockReturnValue(pending.promise);
  const getRuntime = async (): Promise<PortableConnectorRuntime> => stagedRuntime;
  const { configurationSelection, getConfiguration } = show(async () => toolsResponse, 'configuration', { getRuntime, checkConfiguration });
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } });
  await openConfiguration();
  press('Check configuration');
  expect(checkConfiguration).toHaveBeenCalledTimes(1);
  const signal = checkConfiguration.mock.calls[0][2];
  if (!component) throw new Error('Missing mounted workspace');
  await unmount(component);
  component = undefined;
  expect(configurationSelection.connectorId).toBeUndefined();
  expect(signal.aborted).toBe(true);

  const next = show(async () => toolsResponse, 'configuration', { getRuntime }, second);
  next.getConfiguration.mockResolvedValue({
    ...unconfiguredConnector, connector: { ...submittedConnector, connector_id: second.id, name: second.name }
  });
  await openConfiguration(second);
  pending.resolve({ valid: true });
  await tick();
  expect(element('dialog form').textContent).not.toContain('Configuration check passed.');
});

test('Configure on another connector selects it without opening the wrong configuration', async (): Promise<void> => {
  const { configurationSelection, getConfiguration, navigate } = show(async () => toolsResponse);
  await tick();
  press(`Open actions for ${second.name}`);
  await tick();
  press('Configure');
  await vi.waitFor(() => expect(configurationSelection.connectorId).toBe(second.id));
  expect(navigate).toHaveBeenCalledExactlyOnceWith('/admin/portable-connectors?connector=second&capability=tools');
  expect(document.querySelector('dialog')).toBeNull();
  expect(getConfiguration).not.toHaveBeenCalled();
});

test('edits the clicked Portable row using the shared modal without leaving the Tools deep link', async (): Promise<void> => {
  overrideApi.get.mockResolvedValue({
    connector_kind: 'portable', connector_id: second.id,
    base_description: 'Submitted search description', effective_description: 'Submitted search description',
    override: { state: 'system', revision: 0 }
  });
  const { url, navigate, getConfiguration } = show(async () => toolsResponse);
  await openActions(second);
  press('Edit capability description');
  await vi.waitFor(() => expect(element<HTMLTextAreaElement>('dialog textarea[readonly]').value).toBe('Submitted search description'));

  expect(overrideApi.get).toHaveBeenCalledExactlyOnceWith('portable', second.id);
  expect(element('dialog h2').textContent).toBe('Edit capability description');
  press('Close');
  await vi.waitFor(() => expect(document.querySelector('dialog')).toBeNull());
  expect(document.activeElement).toBe(button(`Open actions for ${second.name}`));
  expect(navigate).not.toHaveBeenCalled();
  expect(getConfiguration).not.toHaveBeenCalled();
  expect(url.searchParams.get('capability')).toBe('tools');
  expect(url.searchParams.get('connector')).toBe(selected.id);
});

test('checks current unsaved values when a runtime is loaded and supported, without saving or refreshing', async (): Promise<void> => {
  const runtime = Promise.withResolvers<PortableConnectorRuntime>();
  const pending = Promise.withResolvers<ConnectorConfigurationCheckResult>();
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockReturnValue(runtime.promise);
  const checkConfiguration = vi.fn<PortableConnectors['checkConfiguration']>().mockReturnValue(pending.promise);
  const replaceConfiguration = vi.fn<PortableConnectors['replaceConfiguration']>();
  const { getConfiguration, navigate } = show(async () => toolsResponse, 'configuration', { getRuntime, checkConfiguration, replaceConfiguration });
  await openConfiguration();
  expect(button('Check configuration')).toBeUndefined();
  runtime.resolve(stagedRuntime);
  await vi.waitFor(() => expect(button('Check configuration')).toBeDefined());
  const workspace = element<HTMLInputElement>('form input[name="workspace"]');
  const changeWorkspace = (value: string): void => {
    workspace.value = value;
    workspace.dispatchEvent(new Event('input', { bubbles: true }));
  };
  changeWorkspace('');
  press('Check configuration');
  await vi.waitFor(() => expect(element('form [role="alert"]').textContent).toContain('Workspace must have at least 1 characters.'));
  expect(checkConfiguration).not.toHaveBeenCalled();

  changeWorkspace('Unsaved');
  element<HTMLButtonElement>('form [role="combobox"]').click();
  await tick();
  const preview = Array.from(document.querySelectorAll<HTMLElement>('dialog [role="option"]'))
    .find((option) => option.textContent.trim() === 'preview');
  if (!preview) throw new Error('Missing portable configuration mode');
  preview.click();
  await tick();

  press('Check configuration');
  press('Check configuration');
  element('dialog form').dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
  await tick();
  expect(element<HTMLButtonElement>('dialog form button[type="submit"]').disabled).toBe(true);
  expect(checkConfiguration).toHaveBeenCalledExactlyOnceWith(selected.id, {
    configuration: { workspace: 'Unsaved', mode: 'preview' }
  }, expect.any(AbortSignal));
  pending.resolve({ valid: true });
  await vi.waitFor(() => expect(element('dialog form [role="status"]').textContent).toBe('Configuration check passed.'));
  expect(workspace.value).toBe('Unsaved');
  expect(element<HTMLButtonElement>('dialog form button[type="submit"]').disabled).toBe(false);
  expect(replaceConfiguration).not.toHaveBeenCalled();
  expect(navigate).not.toHaveBeenCalled();
  expect(getRuntime).toHaveBeenCalledTimes(1);
  expect(getConfiguration).toHaveBeenCalledTimes(1);

  changeWorkspace('Changed after check');
  await tick();
  expect(element('dialog[open] form').textContent).not.toContain('Configuration check passed.');
});

test.each([
  { error: undefined, message: 'The connector rejected this configuration.' },
  { error: new HttpError(422, 'Unsafe detail', {}), message: 'Review the values and try again.' },
  { error: new HttpError(409, 'Unsafe detail', {}), message: 'Configuration check is unavailable.' },
  { error: new HttpError(503, 'Unsafe detail', {}), message: 'Configuration check is unavailable.' }
])('renders safe check feedback: $message', async ({ error, message }): Promise<void> => {
  const checkConfiguration = vi.fn<PortableConnectors['checkConfiguration']>(async () => {
    if (error) throw error;
    return { valid: false, message: 'Unsafe detail', field_messages: { workspace: 'Unsafe detail' } };
  });
  const { getConfiguration } = show(async () => toolsResponse, 'configuration', { getRuntime: async () => stagedRuntime, checkConfiguration });
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } });
  await openConfiguration();
  press('Check configuration');
  await vi.waitFor(() => expect(element('dialog[open] form [role="alert"]').textContent).toContain(message));
  expect(element('dialog form').textContent).not.toContain('Unsafe detail');
  expect(element<HTMLButtonElement>('dialog form button[type="submit"]').disabled).toBe(false);
});

test('ignores a superseded check after editing or closing the configuration', async (): Promise<void> => {
  const edited = Promise.withResolvers<ConnectorConfigurationCheckResult>();
  const closed = Promise.withResolvers<ConnectorConfigurationCheckResult>();
  const checkConfiguration = vi.fn<PortableConnectors['checkConfiguration']>()
    .mockReturnValueOnce(edited.promise)
    .mockReturnValueOnce(closed.promise);
  const { getConfiguration } = show(async () => toolsResponse, 'configuration', { getRuntime: async () => stagedRuntime, checkConfiguration });
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } });
  await openConfiguration();
  press('Check configuration');
  const workspace = element<HTMLInputElement>('form input[name="workspace"]');
  workspace.value = 'Edited while checking';
  workspace.dispatchEvent(new Event('input', { bubbles: true }));
  await tick();
  expect(element<HTMLButtonElement>('form button[aria-busy="true"]').disabled).toBe(true);
  edited.resolve({ valid: true });
  await vi.waitFor(() => expect(button('Check configuration')?.disabled).toBe(false));
  expect(element('form').textContent).not.toContain('Configuration check passed.');

  press('Check configuration');
  expect(checkConfiguration).toHaveBeenCalledTimes(2);
  const signal = checkConfiguration.mock.calls[1][2];
  press('Close');
  await vi.waitFor(() => expect(document.querySelector('dialog')).toBeNull());
  expect(signal.aborted).toBe(true);
  expect(document.activeElement).toBe(button(`Open actions for ${selected.name}`));
  await openConfiguration();
  closed.resolve({ valid: true });
  await tick();
  expect(element('form').textContent).not.toContain('Configuration check passed.');
  expect(element<HTMLInputElement>('form input[name="workspace"]').value).toBe('Edited while checking');
});

test('a successful configuration save updates the configuration summary and refreshes separate readiness', async (): Promise<void> => {
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>()
    .mockResolvedValueOnce(stagedRuntime)
    .mockResolvedValueOnce({ ...stagedRuntime, ready: true, diagnostic: 'ready' });
  const configuration = { workspace: 'Stored', mode: 'review' };
  const persisted = { ...unconfiguredConnector, connector: { ...submittedConnector, configured: true }, configuration };
  const pending = Promise.withResolvers<typeof persisted>();
  const replaceConfiguration = vi.fn<PortableConnectors['replaceConfiguration']>().mockReturnValue(pending.promise);
  const checkConfiguration = vi.fn<PortableConnectors['checkConfiguration']>();
  const { getConfiguration } = show(async () => ({ status: 'unavailable' }), 'configuration', { getRuntime, replaceConfiguration, checkConfiguration });
  const sidebarMetadata = element('ul[aria-label="Connectors"] [aria-pressed="true"] .connector-meta');
  expect(sidebarMetadata.textContent).toBe('Not configured');
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, configuration });
  await openConfiguration();
  await vi.waitFor(() => expect(element<HTMLInputElement>('form input[type="text"]').value).toBe('Stored'));
  expect(document.body.textContent).toContain('Runtime configuration has not passed a check yet');
  element('form').dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
  press('Check configuration');
  await vi.waitFor(() => expect(button('Check configuration')?.disabled).toBe(true));
  expect(checkConfiguration).not.toHaveBeenCalled();
  pending.resolve(persisted);
  await vi.waitFor(() => expect(document.querySelector('dialog')).toBeNull());
  expect(document.activeElement).toBe(button(`Open actions for ${selected.name}`));
  await vi.waitFor(() => expect(document.body.textContent).toContain('Runtime ready'));
  expect(getRuntime).toHaveBeenCalledTimes(2);
  const detail = element('article[aria-labelledby]');
  expect(detail.textContent).toContain('Configured');
  expect(detail.textContent).not.toContain('Not configured');
  expect(sidebarMetadata.textContent).toBe('Configured');
});

test.each([
  { response: { status: 'keys_only', tool_keys: ['lookup_record'] }, message: 'Only tool keys are available' },
  { response: { status: 'available', tools: [] }, message: 'No tools are reported' },
  { response: { status: 'unavailable' }, message: 'Tool inventory is unavailable' }
] satisfies { response: PortableConnectorTools; message: string }[])('renders $response.status inventory without inventing metadata', async ({ response, message }): Promise<void> => {
  show(async () => response);
  await vi.waitFor(() => expect(document.body.textContent).toContain(message));
  if (response.status === 'keys_only') expect(element('li code').textContent).toBe('lookup_record');
  expect(document.querySelector('textarea, [role="alert"]')).toBeNull();
  expect(document.body.textContent).not.toMatch(/No parameters|description provided|Could not load/);
});

test('a read failure is distinct from unavailable inventory and can be retried', async (): Promise<void> => {
  const getTools = vi.fn<PortableConnectors['getTools']>()
    .mockRejectedValueOnce(new HttpError(503, 'Unavailable', null))
    .mockResolvedValue({ status: 'unavailable' });
  show(getTools);
  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain('Could not load the portable connector tools.'));
  const retry = Array.from(document.querySelectorAll('button')).find((button) => button.textContent.trim() === 'Reload tools');
  if (!retry) throw new Error('Missing tools retry.');
  retry.click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('Tool inventory is unavailable'));
  expect(getTools).toHaveBeenCalledTimes(2);
});

test('a connector removed after the workspace loaded is not empty or unavailable inventory', async (): Promise<void> => {
  show(async () => { throw new HttpError(404, 'Not Found', null); });
  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain('This portable connector could not be found.'));
  expect(document.body.textContent).not.toMatch(/No tools|Tool inventory is unavailable|Reload tools/);
});

function button(name: string): HTMLButtonElement | undefined {
  return Array.from(document.querySelectorAll('button')).find((item) => (item.getAttribute('aria-label') ?? item.textContent?.trim()) === name);
}

function press(name: string): void {
  const control = button(name);
  if (!control) throw new Error(`Missing button: ${name}`);
  control.click();
}

function activationToggle(name: string = stagedTool.operation_name): HTMLInputElement | null {
  return document.querySelector<HTMLInputElement>(`input[type="checkbox"][aria-label="${name} activation"]`);
}

function flipActivation(): void {
  const toggle = activationToggle();
  if (!toggle) throw new Error('Missing tool activation toggle.');
  toggle.click();
}

async function requestPublication(action: 'Publish' | 'Unpublish'): Promise<HTMLButtonElement> {
  await openActions();
  expect(button(action)?.getAttribute('role')).toBe('menuitem');
  press(action);
  await tick();
  expect(element('dialog[open] h2').textContent).toBe(`${action} ${selected.name}?`);
  expect(button(`Open actions for ${selected.name}`)?.getAttribute('aria-expanded')).toBe('false');
  const cancel = button('Cancel');
  expect(cancel?.closest('dialog[open]')).not.toBeNull();
  expect(document.activeElement).toBe(cancel);
  const confirm = button(action);
  if (!confirm) throw new Error(`Missing ${action} confirmation`);
  expect(confirm.closest('dialog[open]')).not.toBeNull();
  return confirm;
}

test('only the selected row offers publication after its runtime loads, and cancel restores focus without writing', async (): Promise<void> => {
  const runtime = Promise.withResolvers<PortableConnectorRuntime>();
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockReturnValue(runtime.promise);
  const setPublication = vi.fn<PortableConnectors['setPublication']>();
  const { url, navigate } = show(async () => toolsResponse, 'tools', { getRuntime, setPublication });
  await openActions();
  expect(button('Publish')).toBeUndefined();

  runtime.resolve(stagedRuntime);
  await vi.waitFor(() => expect(button('Publish')).toBeDefined());
  press(`Open actions for ${selected.name}`);
  await tick();
  await openActions(second);
  expect(button('Configure')).toBeDefined();
  expect(button('Publish')).toBeUndefined();
  expect(button('Unpublish')).toBeUndefined();
  expect(getRuntime).toHaveBeenCalledExactlyOnceWith(selected.id, expect.any(AbortSignal));
  press(`Open actions for ${second.name}`);
  await tick();

  await requestPublication('Publish');
  expect(setPublication).not.toHaveBeenCalled();
  press('Cancel');
  await vi.waitFor(() => expect(document.activeElement).toBe(button(`Open actions for ${selected.name}`)));
  expect(document.querySelector('dialog')).toBeNull();
  expect(setPublication).not.toHaveBeenCalled();
  expect(navigate).not.toHaveBeenCalled();
  expect(url.searchParams.get('connector')).toBe(selected.id);
  expect(url.searchParams.get('capability')).toBe('tools');
});

test('updates publication and activation from returned state without leaving Tools or clearing the configuration draft', async (): Promise<void> => {
  const published: PortableConnectorRuntime = { ...stagedRuntime, published: true, ready: true, diagnostic: 'ready', can_publish: false };
  const enabled = { ...published, tools: [{ ...stagedTool, enabled: true, can_enable: false }] };
  const withdrawn: PortableConnectorRuntime = { ...enabled, published: false, supported: false, ready: false, diagnostic: 'unsupported_deployment' };
  const disabled = { ...withdrawn, tools: [{ ...stagedTool, can_enable: false }] };
  const setPublication = vi.fn<PortableConnectors['setPublication']>().mockResolvedValueOnce(published).mockResolvedValueOnce(withdrawn);
  const saveToolSettings = vi.fn<PortableConnectors['saveToolSettings']>().mockResolvedValueOnce(acknowledgment(enabled)).mockResolvedValueOnce(acknowledgment(disabled));
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(stagedRuntime).mockResolvedValueOnce(enabled).mockResolvedValueOnce(disabled);
  const { url, navigate } = show(async () => toolsResponse, 'tools', { getRuntime, setPublication, saveToolSettings });
  const detail = element('article[aria-labelledby]');
  const sidebarMetadata = element('ul[aria-label="Connectors"] [aria-pressed="true"] .connector-meta');
  await vi.waitFor(() => expect(activationToggle()?.checked).toBe(false));
  expect(detail.textContent).toContain('Unpublished');
  expect(sidebarMetadata.textContent).toBe('Not configured');
  expect(button('Publish')).toBeUndefined();
  await openConfiguration();
  const workspace = element<HTMLInputElement>('dialog input[name="workspace"]');
  workspace.value = 'Unsaved workspace';
  workspace.dispatchEvent(new Event('input', { bubbles: true }));
  press('Close');
  await tick();

  const publish = await requestPublication('Publish');
  expect(setPublication).not.toHaveBeenCalled();
  publish.click();
  await vi.waitFor(() => expect(document.activeElement).toBe(button(`Open actions for ${selected.name}`)));
  expect(detail.textContent).toContain('Published');
  expect(sidebarMetadata.textContent).toBe('Not configured');
  expect(activationToggle()?.checked).toBe(false);
  expect(setPublication).toHaveBeenCalledExactlyOnceWith(selected.id, true, expect.any(AbortSignal));

  flipActivation();
  await vi.waitFor(() => expect(button('Save tools')?.disabled).toBe(false));
  expect(activationToggle()?.checked).toBe(true);
  flipActivation();
  await vi.waitFor(() => expect(button('Save tools')?.disabled).toBe(true));
  expect(activationToggle()?.checked).toBe(false);
  flipActivation();
  await vi.waitFor(() => expect(button('Save tools')?.disabled).toBe(false));
  expect(saveToolSettings).not.toHaveBeenCalled();
  press('Save tools');
  await vi.waitFor(() => expect(detail.textContent).toContain('All tool changes saved'));
  expect(activationToggle()?.checked).toBe(true);
  expect(saveToolSettings).toHaveBeenCalledExactlyOnceWith(selected.id, { tools: [{ tool_id: 'lookup_record', activation_status: 'enabled' }] }, expect.any(AbortSignal));

  (await requestPublication('Unpublish')).click();
  await vi.waitFor(() => expect(detail.textContent).toContain('Runtime unsupported'));
  await openActions();
  expect(button('Publish')).toBeUndefined();
  expect(button('Unpublish')).toBeUndefined();
  expect(setPublication).toHaveBeenLastCalledWith(selected.id, false, expect.any(AbortSignal));
  press(`Open actions for ${selected.name}`);
  await tick();
  flipActivation();
  await vi.waitFor(() => expect(button('Save tools')?.disabled).toBe(false));
  expect(activationToggle()?.checked).toBe(false);
  press('Save tools');
  await vi.waitFor(() => expect(activationToggle()).toBeNull());
  expect(saveToolSettings).toHaveBeenLastCalledWith(selected.id, { tools: [{ tool_id: 'lookup_record', activation_status: 'disabled' }] }, expect.any(AbortSignal));
  expect(navigate).not.toHaveBeenCalled();
  expect(url.searchParams.get('capability')).toBe('tools');
  expect(detail.textContent).toContain('Find a record.');
  await openConfiguration();
  expect(element<HTMLInputElement>('dialog input[name="workspace"]').value).toBe('Unsaved workspace');
});

test('does not confirm publication if authoritative runtime state changes the requested action', async (): Promise<void> => {
  const setPublication = vi.fn<PortableConnectors['setPublication']>();
  const enabled: PortableConnectorRuntime = { ...stagedRuntime, published: true, can_publish: false, tools: [{ ...stagedTool, enabled: true, can_enable: false }] };
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(stagedRuntime).mockResolvedValueOnce(enabled);
  const saveToolSettings: PortableConnectors['saveToolSettings'] = async () => acknowledgment(enabled);
  show(async () => toolsResponse, 'tools', { getRuntime, setPublication, saveToolSettings });
  const confirm = await requestPublication('Publish');
  flipActivation();
  await vi.waitFor(() => expect(button('Save tools')?.disabled).toBe(false));
  press('Save tools');
  await vi.waitFor(() => expect(element('article[aria-labelledby]').textContent).toContain('Published'));

  confirm.click();
  await vi.waitFor(() => expect(document.activeElement).toBe(button(`Open actions for ${selected.name}`)));
  expect(setPublication).not.toHaveBeenCalled();
  expect(document.querySelector('dialog')).toBeNull();
  await openActions();
  expect(button('Publish')).toBeUndefined();
  expect(button('Unpublish')).toBeDefined();
});

test('an unsupported runtime still offers withdrawal for existing publication and activation', async (): Promise<void> => {
  const unsupported = {
    ...inactiveRuntime, published: true,
    tools: [
      { ...stagedTool, enabled: true, can_enable: false },
      { ...stagedTool, operation_name: 'never_enabled', can_enable: false }
    ]
  };
  const setPublication = vi.fn<PortableConnectors['setPublication']>().mockResolvedValue({ ...unsupported, published: false });
  show(async () => ({ status: 'keys_only', tool_keys: ['lookup_record', 'never_enabled'] }), 'tools', { getRuntime: async () => unsupported, setPublication });
  await vi.waitFor(() => expect(activationToggle()?.checked).toBe(true));
  expect(activationToggle('never_enabled')).toBeNull();
  expect(document.querySelector('#invocation-lookup_record')).toBeNull();
  (await requestPublication('Unpublish')).click();
  expect(setPublication).toHaveBeenCalledExactlyOnceWith(selected.id, false, expect.any(AbortSignal));
  await vi.waitFor(() => expect(element('article[aria-labelledby]').textContent).toContain('Unpublished'));
  await openActions();
  expect(button('Publish')).toBeUndefined();
  expect(button('Unpublish')).toBeUndefined();
  expect(activationToggle()?.checked).toBe(true);
});

function invocationSelect(): HTMLButtonElement {
  return element<HTMLButtonElement>('#invocation-lookup_record');
}

async function chooseInvocationMode(mode: 'direct' | 'ask'): Promise<void> {
  invocationSelect().click();
  await tick();
  element<HTMLElement>(`li[role="option"][id$="-option-${mode}"]`).click();
  await tick();
}

const revisionConflict = new HttpError(409, 'Conflict', {
  code: 'invocation_policy_revision_conflict',
  conflicts: [{ tool_id: stagedTool.operation_name, expected_revision: 0, current_mode: 'direct', current_revision: 3 }]
});

test('stages policy on an unpublished disabled tool without enabling or publishing', async (): Promise<void> => {
  const runtime: PortableConnectorRuntime = { ...stagedRuntime, can_publish: false, tools: [{ ...stagedTool, can_enable: false }] };
  const saved: PortableConnectorRuntime = { ...runtime, tools: [{ ...runtime.tools[0], invocation_mode: 'ask', policy_revision: 1 }] };
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(runtime).mockResolvedValueOnce(saved);
  const saveToolSettings = vi.fn<PortableConnectors['saveToolSettings']>().mockResolvedValue(acknowledgment(saved));
  const setPublication = vi.fn<PortableConnectors['setPublication']>();
  show(async () => toolsResponse, 'tools', { getRuntime, saveToolSettings, setPublication });
  await vi.waitFor(() => expect(invocationSelect().textContent).toContain('Direct'));
  expect(invocationSelect().disabled).toBe(false);
  expect(activationToggle()).toBeNull();
  await chooseInvocationMode('ask');
  await vi.waitFor(() => expect(invocationSelect().textContent).toContain('Ask for approval'));
  expect(saveToolSettings).not.toHaveBeenCalled();
  press('Save tools');
  await vi.waitFor(() => expect(button('Save tools')?.disabled).toBe(true));
  expect(saveToolSettings).toHaveBeenCalledExactlyOnceWith(selected.id, { tools: [{ tool_id: stagedTool.operation_name, invocation_mode: 'ask', expected_policy_revision: 0 }] }, expect.any(AbortSignal));
  expect(setPublication).not.toHaveBeenCalled();
  expect(document.body.textContent).toContain('Ask requires an approval-capable MCP client and cannot run through execute_code.');
  expect(activationToggle()).toBeNull();
  expect(document.body.textContent).toContain('Unpublished');
});

test('saves a combined tool draft atomically and retries conflicts only on another explicit save', async (): Promise<void> => {
  const refresh = Promise.withResolvers<PortableConnectorRuntime>();
  const saved: PortableConnectorRuntime = { ...stagedRuntime, tools: [{ ...stagedTool, enabled: true, can_enable: false, invocation_mode: 'ask', policy_revision: 6 }] };
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(stagedRuntime).mockReturnValueOnce(refresh.promise).mockResolvedValueOnce(saved);
  const saveToolSettings = vi.fn<PortableConnectors['saveToolSettings']>().mockRejectedValueOnce(revisionConflict).mockResolvedValueOnce(acknowledgment(saved));
  show(async () => toolsResponse, 'tools', { getRuntime, saveToolSettings });
  await vi.waitFor(() => expect(invocationSelect().textContent).toContain('Direct'));
  await chooseInvocationMode('ask');
  flipActivation();
  await vi.waitFor(() => expect(button('Save tools')?.disabled).toBe(false));
  expect(saveToolSettings).not.toHaveBeenCalled();
  press('Save tools');
  element('section form').dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
  const change = { tool_id: stagedTool.operation_name, activation_status: 'enabled', invocation_mode: 'ask' };
  expect(saveToolSettings).toHaveBeenCalledExactlyOnceWith(selected.id, { tools: [{ ...change, expected_policy_revision: 0 }] }, expect.any(AbortSignal));
  await vi.waitFor(() => expect(getRuntime).toHaveBeenCalledTimes(2));
  expect(invocationSelect().disabled).toBe(true);
  expect(activationToggle()?.disabled).toBe(true);
  refresh.resolve({ ...stagedRuntime, tools: [{ ...stagedTool, policy_revision: 5 }] });
  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain('Policy changed by another administrator'));
  expect(invocationSelect().textContent).toContain('Ask for approval');
  expect(activationToggle()?.checked).toBe(true);
  expect(saveToolSettings).toHaveBeenCalledTimes(1);

  press('Save tools');
  await vi.waitFor(() => expect(button('Save tools')?.disabled).toBe(true));
  expect(saveToolSettings).toHaveBeenNthCalledWith(2, selected.id, { tools: [{ ...change, expected_policy_revision: 5 }] }, expect.any(AbortSignal));
  expect(document.querySelector('[role="alert"]')).toBeNull();
});

test('aborts policy conflict recovery when leaving the selected connector', async (): Promise<void> => {
  const refresh = Promise.withResolvers<PortableConnectorRuntime>();
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(stagedRuntime).mockReturnValueOnce(refresh.promise);
  const saveToolSettings = vi.fn<PortableConnectors['saveToolSettings']>().mockRejectedValueOnce(revisionConflict);
  show(async () => toolsResponse, 'tools', { getRuntime, saveToolSettings });
  await vi.waitFor(() => expect(invocationSelect().textContent).toContain('Direct'));
  await chooseInvocationMode('ask');
  press('Save tools');
  await vi.waitFor(() => expect(getRuntime).toHaveBeenCalledTimes(2));
  if (!component) throw new Error('Missing portable workspace.');
  await unmount(component);
  show(async () => toolsResponse, 'tools', {}, second);
  expect(getRuntime.mock.calls[1][1].aborted).toBe(true);
  refresh.resolve(stagedRuntime);
  await vi.waitFor(() => expect(element('h2').textContent).toBe(second.name));
  expect(document.querySelector('#invocation-lookup_record')).toBeNull();
  expect(saveToolSettings).toHaveBeenCalledTimes(1);
});

test.each([
  ['pinned_source_unavailable', 'Pinned connector source unavailable'],
  ['arbitrary provider reason', 'Could not save tool changes.']
] as const)('shows only host copy for eligibility conflict reason %s', async (reason, message): Promise<void> => {
  const saveToolSettings = vi.fn<PortableConnectors['saveToolSettings']>().mockRejectedValue(new HttpError(409, 'Raw status', {
    detail: { code: 'portable_runtime_not_eligible', reason, message: 'Raw provider output' }
  }));
  const runtime: PortableConnectorRuntime = { ...stagedRuntime, diagnostic: 'rejected' };
  show(async () => toolsResponse, 'tools', { getRuntime: async () => runtime, saveToolSettings });
  await vi.waitFor(() => expect(document.body.textContent).toContain('Runtime configuration was rejected'));
  await chooseInvocationMode('ask');
  press('Save tools');

  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain(message));
  expect(document.body.textContent).not.toContain('Raw provider output');
  expect(document.body.textContent).not.toContain('arbitrary provider reason');
  expect(document.querySelector('#invocation-lookup_record')).toBeNull();
  expect(document.body.textContent).toContain('Find a record.');
});

test.each([
  ['unconfirmed', 'Could not confirm the runtime change.'],
  ['acknowledged', 'Tool changes saved, but could not reload the runtime state.'],
  ['stale refresh', 'Tool changes saved, but could not reload the runtime state.']
] as const)('requires a read before more writes after an %s save', async (outcome, message): Promise<void> => {
  const saved: PortableConnectorRuntime = { ...stagedRuntime, tools: [{ ...stagedTool, invocation_mode: 'ask', policy_revision: 1 }] };
  const saveToolSettings = vi.fn<PortableConnectors['saveToolSettings']>();
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(stagedRuntime);
  if (outcome !== 'unconfirmed') {
    saveToolSettings.mockResolvedValue(acknowledgment(saved));
    if (outcome === 'stale refresh') getRuntime.mockResolvedValueOnce(stagedRuntime);
    else getRuntime.mockRejectedValueOnce(new HttpError(404, 'Read failed', null));
  } else {
    saveToolSettings.mockRejectedValue(new HttpError(503, 'Write result unknown', null));
  }
  getRuntime.mockResolvedValueOnce(saved);
  show(async () => toolsResponse, 'tools', { getRuntime, saveToolSettings });
  await vi.waitFor(() => expect(invocationSelect().textContent).toContain('Direct'));
  await chooseInvocationMode('ask');
  press('Save tools');
  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain(message));
  expect(button('Save tools')).toBeUndefined();
  press('Reload runtime');
  await vi.waitFor(() => expect(invocationSelect().textContent).toContain('Ask for approval'));
  expect(button('Save tools')?.disabled).toBe(true);
  expect(saveToolSettings).toHaveBeenCalledTimes(1);
});

test('runtime failure leaves declarations and configuration available without offering mutations', async (): Promise<void> => {
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>()
    .mockRejectedValueOnce(new HttpError(503, 'Unavailable', null))
    .mockResolvedValueOnce(stagedRuntime);
  show(async () => toolsResponse, 'tools', { getRuntime });
  await vi.waitFor(() => expect(document.body.textContent).toContain('Find a record.'));
  expect(element('[role="alert"]').textContent).toContain('Could not load the runtime state.');
  expect(document.querySelector('#invocation-lookup_record')).toBeNull();
  await openActions();
  expect(button('Publish')).toBeUndefined();
  expect(button('Unpublish')).toBeUndefined();
  expect(activationToggle()).toBeNull();
  press('Configure');
  await vi.waitFor(() => expect(document.querySelector('dialog[open] form')).not.toBeNull());
  press('Close');
  await vi.waitFor(() => expect(document.querySelector('dialog')).toBeNull());
  press('Reload runtime');
  await openActions();
  await vi.waitFor(() => expect(button('Publish')).toBeDefined());
  expect(getRuntime).toHaveBeenCalledTimes(2);
});

test.each([
  [new HttpError(409, 'Conflict', null), 'Could not change publication.', true],
  [new HttpError(503, 'Unavailable', null), 'Could not confirm the runtime change.', true],
  [new AuthenticationRequiredError(), 'Sign in again', false],
  [new HttpError(403, 'Forbidden', null), 'You do not have permission', false]
] as const)('does not apply a failed publication write: %s', async (error, message, retry): Promise<void> => {
  const pending = Promise.withResolvers<PortableConnectorRuntime>();
  const setPublication = vi.fn<PortableConnectors['setPublication']>().mockReturnValue(pending.promise);
  show(async () => toolsResponse, 'tools', { getRuntime: async () => stagedRuntime, setPublication });
  const confirm = await requestPublication('Publish');
  confirm.click();
  confirm.click();
  expect(setPublication).toHaveBeenCalledTimes(1);
  await openActions();
  expect(element<HTMLButtonElement>('[role="menuitem"][aria-busy="true"]').disabled).toBe(true);
  expect(document.body.textContent).toContain('Unpublished');
  pending.reject(error);
  await vi.waitFor(() => expect(element('[role="alert"]').textContent).toContain(message));
  expect(button('Publish')).toBeUndefined();
  expect(button('Unpublish')).toBeUndefined();
  expect(activationToggle()).toBeNull();
  expect(Boolean(button('Reload runtime'))).toBe(retry);
  if (retry) expect(document.body.textContent).toContain('Unpublished');
  else expect(document.body.textContent).not.toContain('Unpublished');
  expect(document.body.textContent).toContain('Find a record.');
});

test('ignores a pending runtime write after changing selected connectors', async (): Promise<void> => {
  const pending = Promise.withResolvers<PortableConnectorRuntime>();
  const setPublication = vi.fn<PortableConnectors['setPublication']>().mockReturnValue(pending.promise);
  show(async () => toolsResponse, 'tools', { getRuntime: async () => stagedRuntime, setPublication });
  (await requestPublication('Publish')).click();
  const signal = setPublication.mock.calls[0][2];
  if (!component) throw new Error('Missing portable workspace.');
  await unmount(component);
  show(async () => ({ status: 'unavailable' }), 'tools', {}, second);
  pending.resolve({ ...stagedRuntime, published: true });
  await vi.waitFor(() => expect(element('h2').textContent).toBe(second.name));
  expect(signal.aborted).toBe(true);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Unpublished'));
  expect(button('Unpublish')).toBeUndefined();
});
