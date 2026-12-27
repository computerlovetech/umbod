import { goto, replaceState } from '$app/navigation';
import { mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import { pendingInstallation, submittedConnector } from '#lib/admin/sdk-connectors/fixtures.test-support.js';
import { sdkRow } from '#lib/admin/unified-connectors.js';
import AddConnector from './AddConnector.svelte';
import { AddConnectorState } from './add-connector-state.svelte.js';

const navigation = vi.hoisted(() => ({ state: {}, url: new URL('https://umbod.test/admin/downstream-mcp-connectors') }));
const toastError = vi.hoisted(() => vi.fn<(message: string) => void>());
vi.mock('$app/state', async () => {
  const { fromStore, writable } = await import('svelte/store');
  const historyState = writable<App.PageState>({});
  const reactiveHistory = fromStore(historyState);
  Object.defineProperty(navigation, 'state', { get: () => reactiveHistory.current, set: (state: App.PageState): void => historyState.set(state) });
  return { page: navigation };
});
vi.mock('$app/navigation', () => ({
  goto: vi.fn<typeof goto>(),
  replaceState: vi.fn<typeof replaceState>((url, state): Promise<void> => Promise.resolve().then(() => {
    navigation.url = new URL(url, navigation.url);
    navigation.state = state;
  }))
}));
vi.mock('#lib/components/feedback/index.js', () => ({ useToast: (): { error: typeof toastError } => ({ error: toastError }) }));

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  navigation.state = {};
  navigation.url = new URL('https://umbod.test/admin/downstream-mcp-connectors');
  vi.resetAllMocks();
});

function button(label: string): HTMLButtonElement {
  const control = Array.from(document.querySelectorAll('button')).find((element) => (element.getAttribute('aria-label') ?? element.textContent.trim()).startsWith(label));
  if (!control) throw new Error(`Button not found: ${label}`);
  return control;
}

function pickerDialog(): HTMLDialogElement | null {
  return document.querySelector<HTMLDialogElement>('dialog[open]');
}

async function startHandoff(): Promise<AddConnectorState> {
  const state = new AddConnectorState();
  registerSdkWorkspace(state, unconfigured.id, vi.fn());
  component = mount(AddConnector, { target: document.body, props: { state } });
  await tick();
  button('Add connector').click();
  await tick();
  button('MCP server').click();
  await tick();
  expect(goto).not.toHaveBeenCalled();
  return state;
}

test('keeps the same open picker while loading and hands off when the destination registers', async (): Promise<void> => {
  const load = Promise.withResolvers<void>();
  const cleanup = Promise.withResolvers<void>();
  navigation.url = new URL('https://umbod.test/admin/sdk-connectors?connector=calendar&capability=resources&filter=recent&review_id=pin#details');
  vi.mocked(goto).mockReturnValue(load.promise);
  vi.mocked(replaceState).mockReturnValueOnce(cleanup.promise);
  const state = await startHandoff();
  const picker = pickerDialog();
  expect(picker).not.toBeNull();
  button('Next').click();
  await tick();

  expect(goto).toHaveBeenCalledTimes(1);
  expect(pickerDialog()).toBe(picker);
  expect(button('Next').getAttribute('aria-disabled')).toBe('true');
  expect(button('Close').disabled).toBe(true);
  button('Next').click();
  expect(goto).toHaveBeenCalledTimes(1);

  const create = vi.fn<(trigger: HTMLButtonElement) => void>(() => { expect(pickerDialog()).toBe(picker); });
  expect(goto).toHaveBeenCalledWith('/admin/downstream-mcp-connectors?capability=resources&filter=recent#details', { state: { pendingMcpSetup: {} }, reset: false });
  navigation.state = { pendingMcpSetup: {} };
  state.registerSetup({ kind: 'mcp', disabled: () => false, create });
  await vi.waitFor(() => expect(create).toHaveBeenCalledExactlyOnceWith(button('Add connector')));
  expect(pickerDialog()).toBeNull();
  cleanup.reject(new Error('History update failed'));
  await vi.waitFor(() => expect(toastError).toHaveBeenCalledExactlyOnceWith('Could not clear the pending connector setup.'));
  load.resolve();
  await load.promise;
  await tick();
  expect(pickerDialog()).toBeNull();
  expect(toastError).toHaveBeenCalledOnce();
});

test('consumes an MCP review ID once without adding proposal data to the URL', async (): Promise<void> => {
  const mcpSetupId = 'a227e0c3-bcd1-4f4a-b43f-1f13738250be';
  navigation.state = { pendingMcpSetup: { setupId: mcpSetupId } };
  const state = new AddConnectorState();
  const create = vi.fn();
  state.registerSetup({ kind: 'mcp', disabled: () => false, create });
  component = mount(AddConnector, { target: document.body, props: { state } });

  await vi.waitFor(() => expect(create).toHaveBeenCalledExactlyOnceWith(button('Add connector'), mcpSetupId));
  expect(replaceState).toHaveBeenCalledExactlyOnceWith('/admin/downstream-mcp-connectors', {});
  expect(navigation.state).toEqual({});
});

test('preserves the selected connector, capability and fragment when resuming the setup modal', async (): Promise<void> => {
  navigation.url = new URL('https://umbod.test/admin/downstream-mcp-connectors?connector=calendar&capability=prompts#details');
  navigation.state = { pendingMcpSetup: {} };
  const state = new AddConnectorState();
  const create = vi.fn<(trigger: HTMLButtonElement) => void>();
  state.registerSetup({ kind: 'mcp', disabled: () => false, create });
  component = mount(AddConnector, { target: document.body, props: { state } });

  await vi.waitFor(() => expect(create).toHaveBeenCalledExactlyOnceWith(button('Add connector')));
  expect(replaceState).toHaveBeenCalledExactlyOnceWith('/admin/downstream-mcp-connectors?connector=calendar&capability=prompts#details', {});
  expect(goto).not.toHaveBeenCalled();
});

test('keeps the selected type and re-enables Next when navigation fails', async (): Promise<void> => {
  const load = Promise.withResolvers<void>();
  vi.mocked(goto).mockReturnValue(load.promise);
  await startHandoff();
  const picker = pickerDialog();
  expect(picker).not.toBeNull();
  const next = button('Next');
  next.focus();
  next.click();
  await tick();
  load.reject(new Error('Unavailable'));
  await expect(load.promise).rejects.toThrow('Unavailable');
  await vi.waitFor(() => expect(next.hasAttribute('aria-disabled')).toBe(false));
  expect(document.activeElement).toBe(next);

  expect(pickerDialog()).toBe(picker);
  expect(button('MCP server').getAttribute('aria-pressed')).toBe('true');
  expect(button('Close').disabled).toBe(false);
  expect(toastError).toHaveBeenCalledTimes(1);
});

test('keeps the picker usable when clearing an unsuccessful handoff fails', async (): Promise<void> => {
  vi.mocked(goto).mockImplementation((): Promise<void> => {
    navigation.state = { pendingMcpSetup: {} };
    return Promise.resolve();
  });
  vi.mocked(replaceState).mockRejectedValueOnce(new Error('History update failed'));
  await startHandoff();
  button('Next').click();

  await vi.waitFor(() => expect(toastError).toHaveBeenCalledExactlyOnceWith('Connector setup could not be opened. Try again.'));
  expect(pickerDialog()).not.toBeNull();
  expect(button('Next').hasAttribute('aria-disabled')).toBe(false);
});

function registerSdkWorkspace(state: AddConnectorState, connectorId: string, configureSelected: () => boolean): void {
  state.registerSetup({ kind: 'sdk', selectedConnectorId: connectorId, items: () => [unconfigured], configureSelected, disabled: () => false });
}

async function chooseSdk(rows: readonly ReturnType<typeof sdkRow>[], state: AddConnectorState): Promise<void> {
  component = mount(AddConnector, { target: document.body, props: { state, unifiedRows: rows } });
  await tick();
  button('Add connector').click();
  await tick();
  const sdk = button('SDK connector');
  expect(sdk.textContent).toContain('Configure a connector installed on this server or submitted via MCP.');
  expect(sdk.disabled).toBe(false);
  sdk.click();
  await tick();
  button('Next').click();
  await tick();
  expect(goto).not.toHaveBeenCalled();
  expect(pickerDialog()?.textContent).toContain('Choose an SDK connector');
}

const unconfigured = sdkRow({ ...submittedConnector, configured: false });
const configured = sdkRow({ ...submittedConnector, connector_id: 'configured-sdk', name: 'Already configured', configured: true });

function sdkButton(): HTMLButtonElement {
  const option = pickerDialog()?.querySelector<HTMLButtonElement>('[aria-label="SDK connectors"] button');
  if (!option) throw new Error('Missing SDK connector');
  expect(option.textContent).toContain(unconfigured.name);
  return option;
}

function downstreamSetup(): AddConnectorState {
  const state = new AddConnectorState();
  state.registerSetup({ kind: 'mcp', disabled: () => false, create: vi.fn() });
  return state;
}

test('requests configuration from the matching SDK workspace after navigation', async (): Promise<void> => {
  const state = downstreamSetup();
  navigation.url.searchParams.set('capability', 'tools');
  await chooseSdk([unconfigured], state);
  const option = sdkButton();
  const navigationComplete = Promise.withResolvers<void>();
  vi.mocked(goto).mockReturnValue(navigationComplete.promise);
  option.click();
  await tick();
  expect(goto).toHaveBeenCalledExactlyOnceWith(`/admin/sdk-connectors?connector=${unconfigured.id}&capability=tools`, { reset: false });
  expect(option.disabled).toBe(true);
  const configureSelected = vi.fn((): boolean => true);
  registerSdkWorkspace(state, unconfigured.id, configureSelected);
  expect(configureSelected).not.toHaveBeenCalled();
  navigationComplete.resolve();
  await vi.waitFor(() => expect(pickerDialog()).toBeNull());
  expect(configureSelected).toHaveBeenCalledOnce();
});

test('opens configuration for the already selected connector without navigating', async (): Promise<void> => {
  const state = new AddConnectorState();
  const configureSelected = vi.fn((): boolean => true);
  registerSdkWorkspace(state, unconfigured.id, configureSelected);
  await chooseSdk([unconfigured], state);
  sdkButton().click();
  await tick();

  expect(configureSelected).toHaveBeenCalledOnce();
  expect(goto).not.toHaveBeenCalled();
  expect(pickerDialog()).toBeNull();
});

test('keeps the picker open when navigation does not select the requested connector', async (): Promise<void> => {
  const state = downstreamSetup();
  const configureSelected = vi.fn((): boolean => true);
  vi.mocked(goto).mockImplementation(async (): Promise<void> => {
    registerSdkWorkspace(state, 'other', configureSelected);
  });
  await chooseSdk([unconfigured], state);
  sdkButton().click();

  await vi.waitFor(() => expect(toastError).toHaveBeenCalledOnce());
  expect(configureSelected).not.toHaveBeenCalled();
  expect(pickerDialog()).not.toBeNull();
  expect(sdkButton().disabled).toBe(false);
});

test('distinguishes installed and submitted connectors with the same name and opens the installed one by ID', async (): Promise<void> => {
  const installed = { ...unconfigured, id: '90b8b07e-b1c2-48ea-938e-974a45e9032d', installation: pendingInstallation };
  await chooseSdk([unconfigured, installed], downstreamSetup());
  const options = pickerDialog()?.querySelectorAll<HTMLButtonElement>('[aria-label="SDK connectors"] button');
  if (!options || options.length !== 2) throw new Error('Expected both SDK connectors');
  const [submittedButton, installedButton] = options;
  expect(submittedButton.textContent).toContain(`${unconfigured.name} · ${unconfigured.id.slice(-8)}`);
  expect(submittedButton.textContent).toContain('Submitted via MCP');
  expect(installedButton.textContent).toContain(`${installed.name} · ${installed.id.slice(-8)}`);
  expect(installedButton.textContent).toContain('Installed · example-tools / Greeter · Generation 12 · Update pending');
  expect(installedButton.textContent).not.toContain('Submitted via MCP');
  installedButton.click();
  await tick();
  expect(goto).toHaveBeenCalledExactlyOnceWith(`/admin/sdk-connectors?connector=${installed.id}`, { reset: false });
});

test('distinguishes ineligible connectors from configured ones', async (): Promise<void> => {
  await chooseSdk([configured, { ...unconfigured, availableActions: [] }], downstreamSetup());
  expect(pickerDialog()?.querySelector('[role="status"].description')?.textContent).toContain('No SDK connectors are eligible for setup.');
  expect(pickerDialog()?.querySelector('[aria-label="SDK connectors"]')).toBeNull();
});

test('omits unavailable setup actions and uses the approved MCP image', async (): Promise<void> => {
  const iconDataUrl = 'data:image/svg+xml;base64,PHN2Zy8+';
  await chooseSdk([
    { ...unconfigured, name: 'Blocked', id: 'blocked', availableActions: [] },
    { ...unconfigured, iconDataUrl }
  ], downstreamSetup());
  expect(pickerDialog()?.textContent).not.toContain('Blocked');
  expect(sdkButton().textContent).toContain('Submitted via MCP');
  expect(sdkButton().querySelector('img')?.getAttribute('src')).toBe(iconDataUrl);
});

test('lists unconfigured SDK connectors but hides configured ones', async (): Promise<void> => {
  await chooseSdk([configured, unconfigured], downstreamSetup());
  expect(sdkButton().textContent).toContain(unconfigured.name);
  expect(pickerDialog()?.textContent).not.toContain(configured.name);
});

test('explains why the list is empty when every connector is configured', async (): Promise<void> => {
  await chooseSdk([configured], downstreamSetup());
  expect(pickerDialog()?.textContent).toContain('All SDK connectors are already configured.');
  expect(pickerDialog()?.querySelector('[aria-label="SDK connectors"]')).toBeNull();
});

test('distinguishes an unavailable SDK inventory from an empty list and keeps MCP setup usable', async (): Promise<void> => {
  const state = new AddConnectorState();
  const create = vi.fn<(trigger: HTMLButtonElement) => void>();
  state.registerSetup({ kind: 'mcp', disabled: (): boolean => false, create });
  component = mount(AddConnector, { target: document.body, props: { state, unifiedRows: [], unavailableKinds: ['sdk'] } });
  await tick();
  button('Add connector').click();
  await tick();
  button('SDK connector').click();
  await tick();
  button('Next').click();
  await tick();
  expect(pickerDialog()?.textContent).toContain('Could not load SDK connectors.');
  button('Back').click();
  await tick();
  button('MCP server').click();
  await tick();
  button('Next').click();
  await tick();
  expect(create).toHaveBeenCalledExactlyOnceWith(button('Add connector'));
  expect(pickerDialog()).toBeNull();
  expect(goto).not.toHaveBeenCalled();
});

test('offers no create action when SDK inventory is empty', async (): Promise<void> => {
  await chooseSdk([], downstreamSetup());
  expect(pickerDialog()?.textContent).toContain('No SDK connectors are installed or have been submitted via MCP.');
  expect(pickerDialog()?.querySelectorAll('button')).toHaveLength(2);
  button('Back').click();
  await tick();
  expect(button('SDK connector').getAttribute('aria-pressed')).toBe('true');
  expect(goto).not.toHaveBeenCalled();
});
