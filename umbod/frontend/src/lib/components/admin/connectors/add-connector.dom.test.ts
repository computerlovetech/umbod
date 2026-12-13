import { goto, replaceState } from '$app/navigation';
import { mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import { submittedConnector } from '#lib/admin/portable-connectors/fixtures.test-support.js';
import { portableRow } from '#lib/admin/unified-connectors.js';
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
  state.registerSetup({ kind: 'mcp', nativeAvailable: () => false, nativeUnavailable: () => false, disabled: () => false, create: vi.fn() });
  component = mount(AddConnector, { target: document.body, props: { state } });
  await tick();
  button('Add connector').click();
  await tick();
  button('OpenAPI specification').click();
  await tick();
  expect(goto).not.toHaveBeenCalled();
  return state;
}

test('keeps the same open picker while loading and hands off when the destination registers', async (): Promise<void> => {
  const load = Promise.withResolvers<void>();
  const cleanup = Promise.withResolvers<void>();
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
  navigation.state = { openConnectorSetup: 'openapi' };
  state.registerSetup({ kind: 'openapi', nativeAvailable: () => false, nativeUnavailable: () => false, disabled: () => false, create });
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
  navigation.state = { openConnectorSetup: 'mcp', mcpSetupId };
  const state = new AddConnectorState();
  const create = vi.fn();
  state.registerSetup({ kind: 'mcp', nativeAvailable: () => false, nativeUnavailable: () => false, disabled: () => false, create });
  component = mount(AddConnector, { target: document.body, props: { state } });

  await vi.waitFor(() => expect(create).toHaveBeenCalledExactlyOnceWith(button('Add connector'), mcpSetupId));
  expect(replaceState).toHaveBeenCalledExactlyOnceWith('/admin/downstream-mcp-connectors', {});
  expect(navigation.state).toEqual({});
});

test('clears only the native setup marker when resuming the setup modal', async (): Promise<void> => {
  navigation.url = new URL('https://umbod.test/admin/connectors?setup=native&connector=calendar&capability=prompts#details');
  navigation.state = { openConnectorSetup: 'native' };
  const state = new AddConnectorState();
  const create = vi.fn<(trigger: HTMLButtonElement) => void>();
  state.registerSetup({ kind: 'native', nativeAvailable: () => true, nativeUnavailable: () => false, disabled: () => false, create });
  component = mount(AddConnector, { target: document.body, props: { state } });

  await vi.waitFor(() => expect(create).toHaveBeenCalledExactlyOnceWith(button('Add connector')));
  expect(replaceState).toHaveBeenCalledExactlyOnceWith('/admin/connectors?connector=calendar&capability=prompts#details', {});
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
  expect(button('OpenAPI specification').getAttribute('aria-pressed')).toBe('true');
  expect(button('Close').disabled).toBe(false);
  expect(toastError).toHaveBeenCalledTimes(1);
});

test('keeps the picker usable when clearing an unsuccessful handoff fails', async (): Promise<void> => {
  vi.mocked(goto).mockImplementation((): Promise<void> => {
    navigation.state = { openConnectorSetup: 'openapi' };
    return Promise.resolve();
  });
  vi.mocked(replaceState).mockRejectedValueOnce(new Error('History update failed'));
  await startHandoff();
  button('Next').click();

  await vi.waitFor(() => expect(toastError).toHaveBeenCalledExactlyOnceWith('Connector setup could not be opened. Try again.'));
  expect(pickerDialog()).not.toBeNull();
  expect(button('Next').hasAttribute('aria-disabled')).toBe(false);
});

function registerPortableWorkspace(state: AddConnectorState, connectorId: string, configureSelected: () => boolean): void {
  state.registerSetup({ kind: 'portable', selectedConnectorId: connectorId, configureSelected, nativeAvailable: () => false, nativeUnavailable: () => false, disabled: () => false });
}

async function choosePortable(rows: readonly ReturnType<typeof portableRow>[], state: AddConnectorState): Promise<void> {
  component = mount(AddConnector, { target: document.body, props: { state, unifiedRows: rows } });
  await tick();
  button('Add connector').click();
  await tick();
  const portable = button('Portable connector');
  expect(portable.textContent).toContain('Configure a portable connector that’s already been submitted.');
  expect(portable.disabled).toBe(false);
  portable.click();
  await tick();
  button('Next').click();
  await tick();
  expect(goto).not.toHaveBeenCalled();
  expect(pickerDialog()?.textContent).toContain('Choose a submitted portable connector');
}

const unconfigured = portableRow({ ...submittedConnector, configured: false });
const configured = portableRow({ ...submittedConnector, connector_id: 'configured-portable', name: 'Already configured', configured: true });

function submittedButton(): HTMLButtonElement {
  const submission = pickerDialog()?.querySelector<HTMLButtonElement>('[aria-label="Submitted portable connectors"] button');
  if (!submission) throw new Error('Missing submitted connector');
  expect(submission.textContent).toContain(unconfigured.name);
  return submission;
}

function downstreamSetup(): AddConnectorState {
  const state = new AddConnectorState();
  state.registerSetup({ kind: 'mcp', nativeAvailable: () => false, nativeUnavailable: () => false, disabled: () => false, create: vi.fn() });
  return state;
}

test('requests configuration from the matching Portable workspace after navigation', async (): Promise<void> => {
  const state = downstreamSetup();
  navigation.url.searchParams.set('capability', 'tools');
  await choosePortable([unconfigured], state);
  const submission = submittedButton();
  const navigationComplete = Promise.withResolvers<void>();
  vi.mocked(goto).mockReturnValue(navigationComplete.promise);
  submission.click();
  await tick();
  expect(goto).toHaveBeenCalledExactlyOnceWith(`/admin/portable-connectors?connector=${unconfigured.id}&capability=tools`, { reset: false });
  expect(submission.disabled).toBe(true);
  const configureSelected = vi.fn((): boolean => true);
  registerPortableWorkspace(state, unconfigured.id, configureSelected);
  expect(configureSelected).not.toHaveBeenCalled();
  navigationComplete.resolve();
  await vi.waitFor(() => expect(pickerDialog()).toBeNull());
  expect(configureSelected).toHaveBeenCalledOnce();
});

test('opens configuration for the already selected connector without navigating', async (): Promise<void> => {
  const state = new AddConnectorState();
  const configureSelected = vi.fn((): boolean => true);
  registerPortableWorkspace(state, unconfigured.id, configureSelected);
  await choosePortable([unconfigured], state);
  submittedButton().click();
  await tick();

  expect(configureSelected).toHaveBeenCalledOnce();
  expect(goto).not.toHaveBeenCalled();
  expect(pickerDialog()).toBeNull();
});

test('keeps the picker open when navigation does not select the requested connector', async (): Promise<void> => {
  const state = downstreamSetup();
  const configureSelected = vi.fn((): boolean => true);
  vi.mocked(goto).mockImplementation(async (): Promise<void> => {
    registerPortableWorkspace(state, 'other', configureSelected);
  });
  await choosePortable([unconfigured], state);
  submittedButton().click();

  await vi.waitFor(() => expect(toastError).toHaveBeenCalledOnce());
  expect(configureSelected).not.toHaveBeenCalled();
  expect(pickerDialog()).not.toBeNull();
  expect(submittedButton().disabled).toBe(false);
});

test('lists unconfigured portable connectors but hides configured ones', async (): Promise<void> => {
  await choosePortable([configured, unconfigured], downstreamSetup());
  expect(submittedButton().textContent).toContain(unconfigured.name);
  expect(pickerDialog()?.textContent).not.toContain(configured.name);
});

test('explains why the list is empty when every submission is configured', async (): Promise<void> => {
  await choosePortable([configured], downstreamSetup());
  expect(pickerDialog()?.textContent).toContain('All submitted portable connectors are already configured.');
  expect(pickerDialog()?.querySelector('[aria-label="Submitted portable connectors"]')).toBeNull();
});

test('offers no create action when no portable connectors have been submitted', async (): Promise<void> => {
  await choosePortable([], downstreamSetup());
  expect(pickerDialog()?.textContent).toContain('No portable connectors have been submitted yet.');
  expect(pickerDialog()?.querySelectorAll('button')).toHaveLength(2);
  button('Back').click();
  await tick();
  expect(button('Portable connector').getAttribute('aria-pressed')).toBe('true');
  expect(goto).not.toHaveBeenCalled();
});
