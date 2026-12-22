import { webcrypto } from 'node:crypto';
import type { BindingBatchReview } from '#lib/components/deletion-review/domain/binding-batch.js';
import { BindingSaveState } from './binding-save-state.svelte.js';
import { BrowserDecisionMarkers } from '#lib/components/standalone-setup/decision-markers.js';
import { stubDecisionLocks } from '#lib/components/standalone-setup/decision-locks.test-support.js';
import { publicationChange } from '#lib/admin/connector-publication.test-support.js';
import * as paths from '$app/paths';
import { mount, tick, unmount } from 'svelte';
import { SvelteURL } from 'svelte/reactivity';
import type { beforeNavigate } from '$app/navigation';
import { afterEach, expect, test, vi } from 'vitest';
import { stubDeletionReview } from '#lib/components/deletion-review/workspace.test-support.js';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import type { ConnectorConfigurationCheckResult } from '#lib/admin/connectors.js';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { PortableHttpAuthentication } from '#lib/admin/portable-connectors/domain/http-authentication.js';
import { portableRevisionReportSchema, type PortableRevisionPin } from '#lib/admin/portable-connectors/domain/revision.js';
import type { Capabilities } from '#lib/admin/capability-contract.js';
import { ConnectorCapabilitiesRoute } from '#lib/admin/connector-capabilities-api.js';
import type { PortableConnectorRuntime } from '#lib/admin/portable-connectors/domain/schemas.js';
import { appliedRevision, availableRevision, revisionDependencies, revisionPair, revisionReceipt, revisionReport, submittedConnector, unchangedRejectedRevisionReport, unconfiguredConnector } from '#lib/admin/portable-connectors/fixtures.test-support.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { portableRow, type UnifiedConnectorRow } from '#lib/admin/unified-connectors.js';
import { AddConnectorState } from '../connectors/add-connector-state.svelte.js';
import PortableConnectorWorkspace from './PortableConnectorWorkspace.svelte';
import { PortableConnectorConfigurationSelection } from './portable-connector-workspace-state.svelte.js';

const navigation = vi.hoisted(() => ({
  url: undefined as URL | undefined,
  beforeNavigate: vi.fn<typeof beforeNavigate>()
}));
vi.mock('$app/state', () => ({ page: { get url(): URL | undefined { return navigation.url; } } }));
vi.mock('$app/navigation', () => ({
  refreshAll: vi.fn(),
  beforeNavigate: navigation.beforeNavigate,
  goto: async (target: string | URL): Promise<void> => {
    if (navigation.url) navigation.url.search = new URL(target, navigation.url).search;
  }
}));
const toastError = vi.hoisted(() => vi.fn());
vi.mock('#lib/components/feedback/index.js', () => ({ useToast: (): object => ({ error: toastError }) }));

const selected = portableRow(submittedConnector);
const activeRevision = revisionPair.expected_active_revision_id;
const targetVersion = 'cefefcc1-c77e-4623-a5ea-5175d56fafc5';
const guards = { expected_active_revision_id: activeRevision, expected_revision: unconfiguredConnector.revision };

function emptySettings(http_authentication: PortableHttpAuthentication): typeof unconfiguredConnector {
  return { ...unconfiguredConnector, fields: [], configuration: {}, http_authentication };
}

const second = { ...selected, id: 'second', name: 'Second portable connector' };
type PortableConnectorTools =
  | { status: 'available'; tools: { operation_name: string; description: string; input_schema: Capabilities<'tools'>['tools'][number]['input_schema'] }[] }
  | { status: 'unavailable' };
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

type Patch = PortableConnectors['capabilities']['patch'];
type ChangePublication = PortableConnectors['publication']['change'];
type LoadInventory = (id: string, signal: AbortSignal) => Promise<PortableConnectorTools>;
type OptionalApi = Omit<PortableConnectors, 'capabilities' | 'configuration'> & {
  patch: Patch;
  replaceConfiguration: PortableConnectors['configuration']['replace'];
  checkConfiguration: PortableConnectors['configuration']['validate'];
};

function acknowledgment(runtime: PortableConnectorRuntime): Capabilities<'tools'> {
  return {
    connector_kind: 'portable', connector_id: selected.id, tools_status: 'available', discovered_at: null,
    tools: runtime.tools.map((tool) => ({
      name: tool.operation_name, title: tool.operation_name, description: '', input_schema: {}, output_schema: null,
      activation_status: tool.enabled ? 'enabled' : 'disabled', invocation_mode: tool.invocation_mode, policy_revision: tool.policy_revision
    }))
  };
}

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  navigation.beforeNavigate.mockClear();
  toastError.mockClear();
  vi.unstubAllGlobals();
  localStorage.clear();
  vi.restoreAllMocks();
});

function completed(review: BindingBatchReview): BindingBatchReview {
  return { ...review, status: 'completed', mutation: 'completed', next_action: 'none', receipt: { ...review.target, saved: true } };
}

function reviewApi(): {
  prepare: ReturnType<typeof vi.fn<PortableConnectors['bindingReviews']['prepare']>>;
  inspect: ReturnType<typeof vi.fn<PortableConnectors['bindingReviews']['inspect']>>;
  decide: ReturnType<typeof vi.fn<PortableConnectors['bindingReviews']['decide']>>;
} {
  return {
    prepare: vi.fn<PortableConnectors['bindingReviews']['prepare']>((connector_id, changes) => Promise.resolve<BindingBatchReview>({
      interaction_id: crypto.randomUUID(), expires_at: new Date(Date.now() + 300000).toISOString(),
      operation: 'save_portable_bindings', mechanism: 'browser_review', consequences: ['Permanent removal.'],
      status: 'pending', mutation: 'not_started', next_action: 'await_decision', receipt: null,
      target: {
        connector_id, active_revision_id: changes.expected_active_revision_id,
        removed: Object.keys(changes.http_targets).filter((id) => !changes.http_targets[id]).sort(),
        updated: Object.keys(changes.http_targets).filter((id) => changes.http_targets[id]).sort(),
        settings: changes.configuration === undefined ? 'unchanged' : 'replace'
      }
    })),
    inspect: vi.fn<PortableConnectors['bindingReviews']['inspect']>().mockRejectedValue(new Error('Unavailable')),
    decide: vi.fn<PortableConnectors['bindingReviews']['decide']>((review, changes) => Promise.resolve<BindingBatchReview>(changes === 'cancel'
      ? { ...review, status: 'cancelled', next_action: 'new_request' } : completed(review)))
  };
}

async function confirmSave(): Promise<void> {
  stubDecisionLocks();
  vi.stubGlobal('crypto', webcrypto);
  await afterPendingUpdates(() => press('Confirm and save'));
  await vi.waitFor(() => expect(element('dialog').textContent).toContain('Not configured'));
  expect(element('dialog').textContent).toContain('Configuration saved.');
}

function show(
  loadInventory: LoadInventory,
  capability: 'tools' | 'prompts' | 'resources' | 'configuration' = 'tools',
  apiOverrides: Partial<OptionalApi> = {},
  connector = selected,
  rows: readonly UnifiedConnectorRow[] = [selected, second, { kind: 'native', id: 'other', name: 'Other connector', status: 'Draft' }],
  revisionPin?: PortableRevisionPin
): {
  bindingReviews: ReturnType<typeof reviewApi>;
  url: SvelteURL;
  getConfiguration: ReturnType<typeof vi.fn<PortableConnectors['configuration']['get']>>;
  navigate: ReturnType<typeof vi.fn<(href: string, options?: { invalidateAll: true; replaceState: true }) => Promise<void>>>;
  configurationSelection: PortableConnectorConfigurationSelection;
} {
  const url = new SvelteURL(`https://umbod.test/admin/portable-connectors?connector=${connector.id}`);
  if (capability !== 'configuration') url.searchParams.set('capability', capability);
  if (revisionPin) url.search = new URLSearchParams(revisionPin).toString();
  navigation.url = url;
  const getConfiguration = vi.fn<PortableConnectors['configuration']['get']>().mockResolvedValue(unconfiguredConnector);
  const replaceConfiguration: PortableConnectors['configuration']['replace'] = async (_id, { configuration = {} }) => ({
    ...unconfiguredConnector, connector: { ...submittedConnector, configured: true }, configuration
  });
  const navigate = vi.fn<(href: string, options?: { invalidateAll: true; replaceState: true }) => Promise<void>>().mockResolvedValue(undefined);
  const configurationSelection = new PortableConnectorConfigurationSelection();
  const bindingReviews = reviewApi();
  component = mount(PortableConnectorWorkspace, {
    target: document.body,
    props: {
      addConnector: new AddConnectorState(),
      configurationSelection,
      api: {
        bindingReviews,
        capabilities: {
          get: async (_kind: 'portable', id: string, _include: readonly ['tools'], signal: AbortSignal): Promise<Capabilities<'tools'>> => {
            const inventory = await loadInventory(id, signal);
            return {
              connector_kind: 'portable', connector_id: id, tools_status: inventory.status, discovered_at: null,
              tools: inventory.status === 'unavailable' ? [] : inventory.tools.map(({ operation_name, description, input_schema }) => ({
                name: operation_name, title: operation_name, description, input_schema, output_schema: null,
                activation_status: 'disabled', invocation_mode: 'direct', policy_revision: 0
              }))
            };
          },
          patch: apiOverrides.patch ?? (async () => { throw new Error('Unexpected tool settings write'); })
        },
        inventory: { get: async () => submittedConnector },
        configuration: {
          get: getConfiguration,
          replace: apiOverrides.replaceConfiguration ?? replaceConfiguration,
          validate: apiOverrides.checkConfiguration ?? (async () => { throw new Error('Unexpected configuration check'); })
        },
        getRuntime: async () => inactiveRuntime,
        getActiveRevision: async () => ({ active_revision_id: activeRevision }),
        getRevisionStatus: async () => ({ active_revision_id: activeRevision, candidate_revision_id: null, published: false, authoring_enabled: true }),
        inspectRevision: async () => { throw new Error('Unexpected revision inspection'); },
        applyRevision: async () => { throw new Error('Unexpected revision write'); },
        publication: { change: async () => { throw new Error('Unexpected publication write'); } },
        ...apiOverrides
      },
      data: {
        connectors: rows.filter((row) => row.kind === 'portable'), selected: connector, nativeAvailable: false, unavailableKinds: [],
        unifiedRows: rows, revisionPin
      },
      navigate
    }
  });
  return { url, getConfiguration, navigate, configurationSelection, bindingReviews };
}

function element<ElementType extends Element>(selector: string): ElementType {
  const match = document.querySelector<ElementType>(selector);
  if (!match) throw new Error(`Missing element: ${selector}`);
  return match;
}

const httpOrigin = 'https://tracker.example';
const httpAuthentication: PortableHttpAuthentication = {
  active_revision_id: activeRevision,
  targets: [{ target_id: 'tracker', description: 'Read tracker items.', token_headers: {}, authentication: null }]
};

function withAuthentication(authentication_type: 'bearer' | 'none'): PortableHttpAuthentication {
  return {
    ...httpAuthentication,
    targets: [{ ...httpAuthentication.targets[0], version: targetVersion, authentication: { origin: httpOrigin, authentication_type } }]
  };
}

function fill(selector: string, value: string): HTMLInputElement {
  const input = element<HTMLInputElement>(selector);
  input.value = value;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  return input;
}

async function chooseBearer(): Promise<void> {
  element<HTMLButtonElement>('dialog [role="combobox"][id$="-tracker-type"]').click();
  await tick();
  const option = [...document.querySelectorAll<HTMLElement>('[role="listbox"] [role="option"]')]
    .find((candidate) => candidate.textContent?.trim() === 'Bearer token');
  if (!option) throw new Error('Missing Bearer token option');
  option.click();
  await tick();
}

test('stages both steps and saves configuration and authentication together', async (): Promise<void> => {
  const missing: PortableConnectorRuntime = {
    ...stagedRuntime, supported: false, diagnostic: 'missing_http_authentication', can_publish: false,
    tools: [{ ...stagedTool, can_enable: false }]
  };
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>()
    .mockResolvedValueOnce(missing).mockResolvedValue(stagedRuntime);
  const pendingAuthentication = Promise.withResolvers<typeof unconfiguredConnector>();
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>().mockReturnValue(pendingAuthentication.promise);
  const checkConfiguration = vi.fn<PortableConnectors['configuration']['validate']>();
  const { getConfiguration, navigate } = show(async () => toolsResponse, 'tools', {
    getRuntime, replaceConfiguration, checkConfiguration
  });

  await afterPendingUpdates(() => expect(document.body.textContent).toContain('HTTP authentication needs configuration'));
  expect(document.body.textContent).not.toContain('Read tracker items.');
  expect(getConfiguration).not.toHaveBeenCalled();
  const configuration = { workspace: 'A', mode: 'preview' };
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, configuration, http_authentication: httpAuthentication });
  await openConfiguration();
  const dialog = element('dialog[open]');
  expect([...dialog.querySelectorAll('li')].map((step) => step.textContent?.trim())).toEqual(['1 Configuration', '2 HTTP authentication']);
  expect(dialog.querySelector('[aria-current="step"]')?.textContent).toContain('Configuration');
  expect(dialog.querySelector('input[name="origin"]')).toBeNull();
  expect(dialogButton('Save configuration')).toBeUndefined();
  expect(dialogButton('Check configuration')).toBeUndefined();
  fill('dialog input[name="workspace"]', '');
  press('Next');
  await afterPendingUpdates(() => expect(document.activeElement).toBe(element('dialog input[name="workspace"]')));
  expect(dialog.textContent).toContain('Workspace must have at least 1 characters.');
  fill('dialog input[name="workspace"]', 'Changed workspace');
  press('Next');
  await afterPendingUpdates(() => expect(document.activeElement?.textContent).toBe('HTTP authentication'));
  expect(dialog.querySelector('input[name="workspace"]')).toBeNull();
  expect(dialog.textContent).toContain('Read tracker items.');

  const origin = fill('dialog input[name="origin"]', `${httpOrigin}/items?private=data`);
  await tick();
  expect(origin.getAttribute('aria-invalid')).toBe('true');
  expect(button('Save configuration')?.disabled).toBe(true);
  fill('dialog input[name="origin"]', 'https://TRACKER.example/');
  await chooseBearer();
  const token = element<HTMLInputElement>('dialog input[name="bearer_token"]');
  expect(token.value).toBe('');
  expect(token.labels?.[0]?.textContent).toBe('Bearer token');
  expect(token.type).toBe('password');
  expect(token.autocomplete).toBe('new-password');
  fill('dialog input[name="bearer_token"]', 'invalid token');
  await tick();
  expect(token.getAttribute('aria-invalid')).toBe('true');
  expect(document.getElementById(token.getAttribute('aria-describedby') ?? '')?.textContent)
    .toBe('Enter a valid bearer token without spaces.');
  expect(button('Save configuration')?.disabled).toBe(true);
  fill('dialog input[name="bearer_token"]', 'fresh-token');
  press('Back');
  await afterPendingUpdates(() => expect(document.activeElement?.textContent).toBe('Configuration'));
  expect(element<HTMLInputElement>('dialog input[name="workspace"]').value).toBe('Changed workspace');
  press('Next');
  await afterPendingUpdates(() => expect(element<HTMLInputElement>('dialog input[name="bearer_token"]').value).toBe('fresh-token'));
  expect(dialogButton('Check configuration')).toBeUndefined();
  expect(checkConfiguration).not.toHaveBeenCalled();
  press('Save configuration');
  await tick();
  expect(button('Back')?.disabled).toBe(true);
  expect(button('Close')?.disabled).toBe(true);
  expect(element<HTMLInputElement>('dialog input[name="bearer_token"]').value).toBe('');
  const beforeNavigate = navigation.beforeNavigate.mock.lastCall?.[0];
  if (!beforeNavigate) throw new Error('Missing workspace navigation guard');
  const cancel = vi.fn();
  beforeNavigate({ type: 'leave', shallow: false, from: null, to: null, willUnload: true, cancel, complete: Promise.resolve() });
  expect(cancel).toHaveBeenCalledOnce();
  expect(element('dialog[open]')).toBe(dialog);
  expect(checkConfiguration).not.toHaveBeenCalled();
  const corrected = { ...configuration, workspace: 'Changed workspace' };
  expect(replaceConfiguration).toHaveBeenCalledExactlyOnceWith(selected.id, {
    ...guards, configuration: corrected,
    http_targets: { tracker: { origin: httpOrigin, authentication_type: 'bearer', bearer_token: 'fresh-token' } }
  }, expect.any(AbortSignal));
  pendingAuthentication.resolve({ ...unconfiguredConnector, configuration: corrected, http_authentication: withAuthentication('bearer') });
  expect(getConfiguration).toHaveBeenCalledOnce();
  await afterPendingUpdates(() => expect(dialog.textContent).toContain('HTTP authentication saved.'));
  expect(dialog.textContent).toContain('Bearer token stored');
  expect(dialog.textContent).not.toContain('fresh-token');
  fill('dialog input[name="origin"]', 'https://new.example');
  await tick();
  expect(button('Save configuration')?.disabled).toBe(true);

  press('Close');
  await tick();
  await openActions();
  expect(button('Publish')).toBeDefined();
  expect(getRuntime).toHaveBeenCalledTimes(2);
  expect(navigate).not.toHaveBeenCalled();
});

test('removes unavailable OAuth2 credentials without first replacing them', async (): Promise<void> => {
  const target = {
    ...httpAuthentication.targets[0], authentication_requirement: 'oauth2' as const, authentication: null,
    credentials_unavailable: true as const, version: targetVersion
  };
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>()
    .mockResolvedValue(emptySettings(httpAuthentication));
  const { getConfiguration, bindingReviews } = show(async () => toolsResponse, 'tools', { replaceConfiguration });
  getConfiguration.mockResolvedValue(emptySettings({ ...httpAuthentication, targets: [target] }));
  await openConfiguration();
  expect(element('dialog').textContent).toContain('Stored credentials unavailable');
  press('Remove');
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(bindingReviews.prepare).toHaveBeenCalledExactlyOnceWith(
    selected.id, { ...guards, expected_http_versions: { tracker: targetVersion }, http_targets: { tracker: null } }, expect.any(AbortSignal)
  ));
  expect(replaceConfiguration).not.toHaveBeenCalled();
  expect(element('dialog').textContent).toContain(targetVersion);
  vi.stubGlobal('navigator', {});
  press('Back to edit');
  await vi.waitFor(() => expect(dialogButton('Save configuration')?.disabled).toBe(false));
  expect(bindingReviews.decide).toHaveBeenCalledExactlyOnceWith(expect.anything(), 'cancel', expect.any(AbortSignal));
  press('Save configuration');
  await afterPendingUpdates(() => expect(bindingReviews.prepare).toHaveBeenCalledTimes(2));
  expect(element('dialog').textContent).toContain('Keep existing settings');
  element('dialog').dispatchEvent(new Event('cancel', { cancelable: true }));
  await vi.waitFor(() => expect(document.querySelector('dialog')).toBeNull());
  expect(bindingReviews.decide).toHaveBeenCalledTimes(2);
  expect(bindingReviews.decide).toHaveBeenLastCalledWith(expect.anything(), 'cancel', expect.any(AbortSignal));
});

test('reviews stored OAuth2 metadata and requires fresh credentials after a provider change', async (): Promise<void> => {
  const target = {
    ...httpAuthentication.targets[0], authentication_requirement: 'oauth2' as const, scopes: ['read'],
    version: targetVersion, authentication: { origin: httpOrigin, authentication_type: 'oauth2' as const,
      token_endpoint: 'https://old.example/token', scopes: ['read', 'write'] }
  };
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>()
    .mockResolvedValue(emptySettings({ ...httpAuthentication, targets: [target] }));
  const { getConfiguration } = show(async () => toolsResponse, 'tools', { replaceConfiguration });
  getConfiguration.mockResolvedValue(emptySettings({ ...httpAuthentication, targets: [target] }));
  await openConfiguration();
  const endpoint = 'dialog input[name="token_endpoint"]';
  const client = 'dialog input[name="client_id"]';
  const secret = 'dialog input[name="client_secret"]';
  expect(element<HTMLInputElement>(endpoint).value).toBe(target.authentication.token_endpoint);
  expect(element<HTMLInputElement>('dialog input[name="scopes"]').value).toBe('read write');
  expect(element<HTMLInputElement>(client).value).toBe('');
  expect(element<HTMLInputElement>(secret).type).toBe('password');
  expect(button('Save configuration')?.disabled).toBe(true);
  fill(client, 'old');
  fill(secret, 'discard');
  await tick();
  fill(endpoint, 'https://new.example/token');
  await tick();
  expect(element<HTMLInputElement>(client).value).toBe('');
  expect(element<HTMLInputElement>(secret).value).toBe('');
  expect(button('Save configuration')?.disabled).toBe(true);
  fill(client, 'fresh');
  fill(secret, 'replacement');
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(element('dialog').textContent).toContain('HTTP authentication saved.'));
  expect(replaceConfiguration).toHaveBeenCalledExactlyOnceWith(selected.id, {
    ...guards, expected_http_versions: { tracker: targetVersion }, http_targets: { tracker: {
      origin: httpOrigin, authentication_type: 'oauth2',
      scopes: ['read', 'write'], token_endpoint: 'https://new.example/token', client_id: 'fresh', client_secret: 'replacement'
    } }
  }, expect.any(AbortSignal));
  expect(element<HTMLInputElement>(secret).value).toBe('');
});

test('rotates all mapped tokens together without reusing drafts after origin changes or removal', async (): Promise<void> => {
  const target = { ...httpAuthentication.targets[0], token_headers: { default: 'X-Api-Key', client_id: 'X-Client' } };
  const stored: PortableHttpAuthentication = {
    ...httpAuthentication, targets: [{ ...target, version: targetVersion, authentication: { origin: httpOrigin, authentication_type: 'header_token' } }]
  };
  const rotatedVersion = '6ac57342-7d6a-4b3b-bfbf-1fed699621b7';
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>()
    .mockResolvedValueOnce(emptySettings({ ...stored, targets: [{ ...stored.targets[0], version: rotatedVersion }] }));
  const { getConfiguration, bindingReviews } = show(async () => toolsResponse, 'tools', { replaceConfiguration });
  getConfiguration.mockResolvedValueOnce(emptySettings(stored)).mockResolvedValue(emptySettings({ ...httpAuthentication, targets: [target] }));
  await openConfiguration();
  const header = element<HTMLInputElement>('dialog input[name="token_headers.default"]');
  expect(header.value).toBe('X-Api-Key');
  expect(header.readOnly).toBe(true);
  expect(document.querySelector('dialog [role="combobox"]')).toBeNull();
  const selector = 'dialog input[name="header_tokens.default"]';
  const token = element<HTMLInputElement>(selector);
  expect(token.type).toBe('password');
  expect(token.value).toBe('');
  expect(token.required).toBe(false);
  expect(button('Save configuration')?.disabled).toBe(true);
  const client = 'dialog input[name="header_tokens.client_id"]';
  fill(selector, 'discard');
  fill(client, 'discard too');
  await tick();
  fill('dialog input[name="origin"]', 'https://other.example');
  await tick();
  expect(token.value).toBe('');
  expect(element<HTMLInputElement>(client).value).toBe('');
  expect(token.required).toBe(true);
  expect(button('Save configuration')?.disabled).toBe(true);
  fill('dialog input[name="origin"]', httpOrigin);
  fill(selector, 'discard');
  press('Remove');
  await tick();
  press('Undo removal');
  await tick();
  expect(element<HTMLInputElement>(selector).value).toBe('');
  fill(selector, 'key:1!');
  await tick();
  expect(element<HTMLInputElement>(client).required).toBe(true);
  expect(button('Save configuration')?.disabled).toBe(true);
  fill(client, 'bad token');
  await tick();
  expect(button('Save configuration')?.disabled).toBe(true);
  fill(client, 'second');
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(element('dialog').textContent).toContain('HTTP authentication saved.'));
  expect(replaceConfiguration).toHaveBeenCalledExactlyOnceWith(selected.id, {
    ...guards, expected_http_versions: { tracker: targetVersion }, http_targets: { tracker: {
      origin: httpOrigin, authentication_type: 'header_token', header_tokens: { default: 'key:1!', client_id: 'second' }
    } }
  }, expect.any(AbortSignal));
  expect(element<HTMLInputElement>(selector).value).toBe('');
  expect(element('dialog').textContent).toContain('Header token stored');
  press('Remove');
  await tick();
  press('Save configuration');
  await confirmSave();
  expect(replaceConfiguration).toHaveBeenCalledOnce();
  expect(bindingReviews.prepare).toHaveBeenCalledExactlyOnceWith(selected.id, {
    ...guards, expected_http_versions: { tracker: rotatedVersion }, http_targets: { tracker: null }
  }, expect.any(AbortSignal));
  fill('dialog input[name="origin"]', httpOrigin);
  await tick();
  expect(element<HTMLInputElement>(selector).required).toBe(true);
  expect(button('Save configuration')?.disabled).toBe(true);
});

test('sets and removes explicit no authentication even without ordinary configuration fields', async (): Promise<void> => {
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>()
    .mockResolvedValueOnce(emptySettings(withAuthentication('none')));
  const { getConfiguration, bindingReviews } = show(async () => toolsResponse, 'tools', { replaceConfiguration });
  getConfiguration.mockResolvedValueOnce({ ...unconfiguredConnector, http_authentication: httpAuthentication, fields: [] }).mockResolvedValue(emptySettings(httpAuthentication));
  await openConfiguration();
  const dialog = element('dialog[open]');
  expect(dialog.textContent).not.toContain('No configuration fields.');
  expect(dialogButton('Next')).toBeUndefined();
  expect(dialogButton('Back')).toBeUndefined();
  expect(dialog.textContent).toContain('Not configured');
  expect(button('Remove')).toBeUndefined();
  fill('dialog input[name="origin"]', httpOrigin);
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(dialog.textContent).toContain('HTTP authentication saved.'));
  expect(replaceConfiguration).toHaveBeenCalledExactlyOnceWith(selected.id, {
    ...guards, configuration: {}, http_targets: { tracker: {
      origin: httpOrigin, authentication_type: 'none'
    } }
  }, expect.any(AbortSignal));
  expect(dialog.textContent).not.toContain('Not configured');
  expect(dialog.textContent).toContain('No authentication');
  expect(document.querySelector('dialog input[type="password"]')).toBeNull();

  press('Remove');
  await tick();
  expect(dialog.textContent).toContain('Will be removed');
  expect(replaceConfiguration).toHaveBeenCalledOnce();
  press('Undo removal');
  await tick();
  expect(button('Save configuration')?.disabled).toBe(true);
  press('Remove');
  await tick();
  press('Save configuration');
  await confirmSave();
  expect(replaceConfiguration).toHaveBeenCalledOnce();
  expect(bindingReviews.prepare).toHaveBeenCalledExactlyOnceWith(selected.id, {
    ...guards, expected_http_versions: { tracker: targetVersion }, http_targets: { tracker: null }
  }, expect.any(AbortSignal));
  expect(dialog.textContent).toContain('Not configured');
  expect(button('Remove')).toBeUndefined();
});

test('adopts returned settings and binding versions even when only settings changed', async (): Promise<void> => {
  const snapshot = { ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' }, http_authentication: httpAuthentication };
  const saved = { ...snapshot, revision: 'b'.repeat(64), configuration: { ...snapshot.configuration, workspace: 'Changed' },
    http_authentication: withAuthentication('bearer') };
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>()
    .mockResolvedValueOnce(saved);
  const { getConfiguration, bindingReviews, configurationSelection } = show(() => Promise.resolve(toolsResponse), 'tools', { replaceConfiguration });
  getConfiguration.mockResolvedValue(snapshot);
  await openConfiguration();
  fill('dialog input[name="workspace"]', 'Changed');
  await tick();
  press('Next');
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(element('dialog').textContent).toContain('Bearer token stored'));
  expect(replaceConfiguration).toHaveBeenCalledExactlyOnceWith(selected.id, {
    ...guards, configuration: saved.configuration, http_targets: {}
  }, expect.any(AbortSignal));
  press('Remove');
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(bindingReviews.prepare).toHaveBeenCalledExactlyOnceWith(selected.id, {
    ...guards, expected_revision: saved.revision, expected_http_versions: { tracker: targetVersion }, http_targets: { tracker: null }
  }, expect.any(AbortSignal)));
  expect(getConfiguration).toHaveBeenCalledOnce();
  configurationSelection.close();
  await tick();
  expect(bindingReviews.decide).toHaveBeenCalledExactlyOnceWith(expect.anything(), 'cancel', expect.any(AbortSignal));
});

test('requires a fresh replacement token before retrying rejected settings and credential changes', async (): Promise<void> => {
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>().mockRejectedValue(new HttpError(422, 'Invalid', {}));
  const { getConfiguration } = show(() => Promise.resolve(toolsResponse), 'tools', { replaceConfiguration });
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, http_authentication: withAuthentication('bearer'), configuration: { workspace: 'Stored', mode: 'review' } });
  await openConfiguration();
  fill('dialog input[name="workspace"]', 'Changed');
  await tick();
  press('Next');
  await tick();
  const token = 'dialog input[name="bearer_token"]';
  fill(token, 'replacement');
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(button('Next')).toBeDefined());
  press('Next');
  await tick();
  expect(element<HTMLInputElement>(token).value).toBe('');
  expect(button('Save configuration')?.disabled).toBe(true);
  fill(token, 'fresh');
  await tick();
  expect(button('Save configuration')?.disabled).toBe(false);
  expect(replaceConfiguration).toHaveBeenCalledOnce();
});

test.each(['reload', 'reopen'] as const)('reconciles the configuration and targets after a stale authentication write: %s', async (recovery): Promise<void> => {
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>().mockRejectedValue(new HttpError(409, 'Conflict', {
    detail: { code: 'configuration_changed' }
  }));
  const { getConfiguration } = show(async () => toolsResponse, 'tools', { replaceConfiguration });
  getConfiguration
    .mockResolvedValueOnce({ ...unconfiguredConnector, http_authentication: withAuthentication('bearer'), configuration: { workspace: 'Old revision', mode: 'review' } })
    .mockResolvedValue({ ...unconfiguredConnector, http_authentication: { active_revision_id: appliedRevision.active_revision_id, targets: [] }, configuration: { workspace: 'New revision', mode: 'review' } });
  await openConfiguration();
  press('Next');
  await tick();
  fill('dialog input[name="bearer_token"]', 'replacement');
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(element('dialog [role="alert"]').textContent).toContain('The configuration or effective revision changed.'));
  expect(document.querySelector('dialog input[type="password"]')).toBeNull();
  if (recovery === 'reload') {
    press('Reload configuration');
  } else {
    press('Close');
    await afterPendingUpdates(() => expect(document.querySelector('dialog')).toBeNull());
    await openConfiguration();
  }
  await afterPendingUpdates(() => expect(element<HTMLInputElement>('dialog input[name="workspace"]').value).toBe('New revision'));
  expect(getConfiguration).toHaveBeenCalledTimes(2);
  expect(replaceConfiguration).toHaveBeenCalledExactlyOnceWith(selected.id, {
    ...guards, expected_http_versions: { tracker: targetVersion },
    http_targets: { tracker: { origin: httpOrigin, authentication_type: 'bearer', bearer_token: 'replacement' } }
  }, expect.any(AbortSignal));
});

test('a competing tab cannot adopt a save or clear its marker when cancelling without Web Locks', async (): Promise<void> => {
  const markers = new BrowserDecisionMarkers(`umbod:binding-review:${selected.id}:`);
  const firstApi = reviewApi();
  const first = new BindingSaveState(selected.id, firstApi, markers);
  const { signal } = new AbortController();
  const { bindingReviews, getConfiguration } = show(() => Promise.resolve(toolsResponse));
  getConfiguration.mockResolvedValue(emptySettings(withAuthentication('none')));
  await openConfiguration();
  press('Remove');
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(dialogButton('Confirm and save')).toBeDefined());
  const prepared = bindingReviews.prepare.mock.results[0];
  if (prepared.type !== 'return') throw new Error('Review was not prepared');
  const own = await prepared.value;
  const changes = { ...guards, expected_http_versions: { tracker: targetVersion }, http_targets: { tracker: null } };
  stubDecisionLocks();
  vi.stubGlobal('crypto', webcrypto);
  await first.prepare({ ...changes, configuration: {} }, signal);
  firstApi.decide.mockRejectedValueOnce(new Error('Lost approval'));
  await first.decide(true, signal);
  const winner = firstApi.decide.mock.calls[0][0];
  const marker = markers.pending('decision');
  expect(marker?.target).toContain(winner.interaction_id);
  press('Confirm and save');
  await vi.waitFor(() => expect(element('dialog [role="alert"]').textContent).toContain('Another review'));
  expect(bindingReviews.decide).not.toHaveBeenCalled();
  expect(bindingReviews.inspect).not.toHaveBeenCalled();
  vi.stubGlobal('navigator', {});
  vi.stubGlobal('crypto', {});
  bindingReviews.decide.mockRejectedValueOnce(new Error('Lost cancellation'));
  bindingReviews.inspect.mockResolvedValueOnce(completed(winner));
  press('Back to edit');
  await vi.waitFor(() => expect(dialogButton('Check status')).toBeDefined());
  expect(bindingReviews.decide).toHaveBeenCalledExactlyOnceWith(own, 'cancel', expect.any(AbortSignal));
  expect(bindingReviews.inspect).toHaveBeenCalledExactlyOnceWith(own.interaction_id, expect.any(AbortSignal));
  expect(element('dialog').textContent).not.toContain('Configuration saved');
  bindingReviews.inspect.mockResolvedValueOnce({ ...own, status: 'cancelled', next_action: 'new_request' });
  press('Check status');
  await vi.waitFor(() => expect(dialogButton('Save configuration')).toBeDefined());
  expect(bindingReviews.decide).toHaveBeenCalledOnce();
  expect(markers.pending('decision')).toEqual(marker);

  stubDecisionLocks();
  vi.stubGlobal('crypto', webcrypto);
  const reopened = new BindingSaveState(selected.id, firstApi, markers);
  expect(reopened.open()).toBe(true);
  firstApi.inspect.mockResolvedValueOnce(completed(winner));
  expect(await reopened.inspect(signal)).toBe(true);
  expect(firstApi.inspect).toHaveBeenLastCalledWith(winner.interaction_id, signal);
  expect(firstApi.decide).toHaveBeenCalledOnce();
  expect(markers.pending('decision')).toBeUndefined();
});

test('reviews a mixed save once and inspects a lost decision after reopening', async (): Promise<void> => {
  const tracker = httpAuthentication.targets[0];
  const targets = [
    tracker, { ...withAuthentication('none').targets[0], target_id: 'notifications' },
    { ...withAuthentication('bearer').targets[0], target_id: 'reporting' }
  ];
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>()
    .mockRejectedValue(new HttpError(503, 'Unavailable', null));
  const { getConfiguration, bindingReviews } = show(async () => toolsResponse, 'tools', { replaceConfiguration });
  const configuration = { workspace: 'Saved', mode: 'review', client_id: 'private-client' };
  const fields = [...unconfiguredConnector.fields, { ...unconfiguredConnector.fields[0], name: 'client_id' }];
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, fields, http_authentication: { ...httpAuthentication, targets }, configuration });
  bindingReviews.decide.mockRejectedValue(new Error('Lost response'));
  await openConfiguration();
  const workspace = ' Changed workspace\t"QA" ';
  fill('dialog input[name="workspace"]', workspace);
  press('Next');
  await tick();
  fill('dialog input[id$="-tracker-origin"]', httpOrigin);
  await chooseBearer();
  fill('dialog input[name="bearer_token"]', 'new-secret');
  press('Remove');
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(element('dialog').textContent).toContain('Permanent removal.'));
  expect(element('dialog').textContent).toContain(httpOrigin);
  expect(element('dialog').textContent).not.toMatch(/new-secret|private-client/);
  expect(element('dialog').textContent).toContain(JSON.stringify(workspace));
  expect(element('dialog').textContent).toContain('"review"');
  expect(bindingReviews.inspect).not.toHaveBeenCalled();
  expect(bindingReviews.decide).not.toHaveBeenCalled();
  const changes = {
    ...guards, configuration: { ...configuration, workspace },
    expected_http_versions: { notifications: targetVersion },
    http_targets: { tracker: { origin: httpOrigin, authentication_type: 'bearer', bearer_token: 'new-secret' }, notifications: null }
  };
  expect(bindingReviews.prepare).toHaveBeenCalledExactlyOnceWith(selected.id, changes, expect.any(AbortSignal));
  stubDecisionLocks();
  vi.stubGlobal('crypto', webcrypto);
  press('Confirm and save');
  await vi.waitFor(() => expect(dialogButton('Check status')).toBeDefined());
  expect(bindingReviews.decide).toHaveBeenCalledExactlyOnceWith(expect.anything(), changes, expect.any(AbortSignal));
  const review = bindingReviews.decide.mock.calls[0][0];
  expect(bindingReviews.inspect).toHaveBeenCalledExactlyOnceWith(review.interaction_id, expect.any(AbortSignal));
  expect(localStorage.length).toBe(1);
  expect(JSON.stringify(localStorage)).not.toMatch(/new-secret|Changed workspace|notifications|tracker/);
  press('Close');
  await tick();
  bindingReviews.inspect.mockResolvedValueOnce(completed({ ...review, target: { ...review.target, updated: [] } }));
  await openActions();
  press('Configure');
  await vi.waitFor(() => expect(dialogButton('Check status')).toBeDefined());
  expect(dialogButton('Save configuration')).toBeUndefined();
  bindingReviews.inspect.mockResolvedValueOnce(completed(review));
  getConfiguration.mockRejectedValueOnce(new Error('Unavailable'));
  press('Check status');
  await vi.waitFor(() => expect(element('dialog').textContent).toContain('Configuration saved, but'));
  expect(getConfiguration).toHaveBeenCalledTimes(2);
  expect(localStorage.length).toBe(0);
  expect(bindingReviews.decide).toHaveBeenCalledOnce();
  expect(replaceConfiguration).not.toHaveBeenCalled();
});

test('clears staged authentication when permission to write configuration is lost', async (): Promise<void> => {
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>().mockRejectedValue(new HttpError(403, 'Denied', null));
  const { getConfiguration } = show(async () => toolsResponse, 'tools', { replaceConfiguration });
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, http_authentication: withAuthentication('bearer'), configuration: { workspace: 'Saved', mode: 'review' } });
  await openConfiguration();
  fill('dialog input[name="workspace"]', 'Changed workspace');
  press('Next');
  await tick();
  fill('dialog input[name="bearer_token"]', 'unsubmitted-token');
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(dialogButton('Reload configuration')).toBeDefined());
  press('Reload configuration');
  await afterPendingUpdates(() => expect(dialogButton('Next')).toBeDefined());
  press('Next');
  await afterPendingUpdates(() => expect(element<HTMLInputElement>('dialog input[name="bearer_token"]').value).toBe(''));
  expect(dialogButton('Save configuration')?.disabled).toBe(true);
});

test('retries a rejected submission after runtime lookup fails without an automatic check', async (): Promise<void> => {
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockRejectedValue(new HttpError(503, 'Unavailable', null));
  const checkConfiguration = vi.fn<PortableConnectors['configuration']['validate']>();
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>()
    .mockRejectedValueOnce(new HttpError(503, 'Unavailable', { detail: { code: 'configuration_unavailable' } }))
    .mockImplementation(async (_id, { configuration = {} }) => ({ ...unconfiguredConnector, configuration }));
  const { getConfiguration } = show(async () => toolsResponse, 'tools', { getRuntime, checkConfiguration, replaceConfiguration });
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } });
  await openConfiguration();
  fill('dialog input[name="workspace"]', 'Draft');
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(element('dialog [role="alert"]').textContent).toContain('Configuration check is unavailable.'));
  expect(replaceConfiguration).toHaveBeenCalledOnce();
  expect(element<HTMLInputElement>('dialog input[name="workspace"]').value).toBe('Draft');
  press('Save configuration');
  await afterPendingUpdates(() => expect(replaceConfiguration).toHaveBeenCalledTimes(2));
  expect(checkConfiguration).not.toHaveBeenCalled();
});

test('explains a rejected default configuration without adding an empty fields step', async (): Promise<void> => {
  const checkConfiguration = vi.fn<PortableConnectors['configuration']['validate']>();
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>().mockRejectedValue(new HttpError(422, 'Invalid', { detail: { code: 'configuration_invalid' } }));
  const { getConfiguration } = show(async () => toolsResponse, 'tools', {
    getRuntime: async () => stagedRuntime, checkConfiguration, replaceConfiguration
  });
  getConfiguration.mockResolvedValue(emptySettings(httpAuthentication));
  await openConfiguration();
  fill('dialog input[name="origin"]', httpOrigin);
  await tick();
  press('Save configuration');
  await afterPendingUpdates(() => expect(element('dialog [role="alert"]').textContent).toContain('The connector rejected its default configuration. Contact the connector author.'));
  expect(checkConfiguration).not.toHaveBeenCalled();
  expect(replaceConfiguration).toHaveBeenCalledOnce();
  expect(element('dialog h4').textContent).toBe('HTTP authentication');
  expect(document.activeElement).toBe(element('dialog h4'));
  expect(element<HTMLInputElement>('dialog input[name="origin"]').value).toBe(httpOrigin);
});

test('retries a failed status refresh without resending the saved configuration', async (): Promise<void> => {
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>()
    .mockResolvedValueOnce(stagedRuntime).mockRejectedValueOnce(new Error('Unavailable')).mockResolvedValue(stagedRuntime);
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>().mockImplementation(async (_id, { configuration = {} }) => ({ ...unconfiguredConnector, configuration }));
  const { getConfiguration } = show(async () => toolsResponse, 'tools', {
    getRuntime, replaceConfiguration, checkConfiguration: async () => ({ valid: true })
  });
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, fields: [] });
  await openConfiguration();
  press('Save configuration');
  await afterPendingUpdates(() => expect(dialogButton('Reload workspace status')).toBeDefined());
  expect(element('dialog').textContent).toContain('Configuration saved.');
  press('Reload workspace status');
  await afterPendingUpdates(() => expect(dialogButton('Reload workspace status')).toBeUndefined());
  expect(getRuntime).toHaveBeenCalledTimes(3);
  expect(replaceConfiguration).toHaveBeenCalledTimes(1);
});

test('clears unsaved tokens on closing and reopening Configuration', async (): Promise<void> => {
  const { getConfiguration } = show(async () => toolsResponse);
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, http_authentication: withAuthentication('bearer'), configuration: { workspace: 'Saved', mode: 'review' } });
  await openConfiguration();
  press('Next');
  await tick();
  fill('dialog input[name="bearer_token"]', 'unsaved-token');
  await tick();
  expect(button('Save configuration')?.disabled).toBe(false);
  press('Close');
  await afterPendingUpdates(() => expect(document.querySelector('dialog')).toBeNull());
  await openConfiguration();
  expect(element('dialog h4').textContent).toBe('Configuration');
  press('Next');
  await tick();
  expect(element<HTMLInputElement>('dialog input[name="bearer_token"]').value).toBe('');
  expect(button('Save configuration')?.disabled).toBe(true);
});

test.each([403, 503])('does not present an incomplete wizard when configuration returns %i', async (status): Promise<void> => {
  const { getConfiguration } = show(async () => toolsResponse);
  getConfiguration.mockRejectedValue(new HttpError(status, 'Unavailable', null));
  await openActions();
  press('Configure');
  await afterPendingUpdates(() => expect(element('dialog [role="alert"]').textContent).toContain('Could not load'));
  expect(dialogButton('Save configuration')).toBeUndefined();
  expect(dialogButton('Next')).toBeUndefined();
  expect(document.querySelector('dialog input[name="origin"]')).toBeNull();
  expect(dialogButton('Reload configuration')).toBeDefined();
});

test('cancels the configuration lookup when leaving the connector', async (): Promise<void> => {
  const pending = Promise.withResolvers<typeof unconfiguredConnector>();
  const { getConfiguration } = show(async () => toolsResponse);
  getConfiguration.mockReturnValue(pending.promise);
  await openActions();
  press('Configure');
  await afterPendingUpdates(() => expect(element('dialog').textContent).toContain('Loading configuration'));
  if (!component) throw new Error('Expected mounted workspace');
  await unmount(component);
  component = undefined;
  const next = show(async () => toolsResponse, 'tools', {}, second);
  next.getConfiguration.mockResolvedValue({ ...unconfiguredConnector, connector: { ...submittedConnector, connector_id: second.id } });
  pending.resolve(emptySettings(httpAuthentication));
  await openConfiguration(second);
  expect(element('dialog').textContent).not.toContain('Read tracker items.');
  expect(getConfiguration.mock.calls[0][1]?.aborted).toBe(true);
});

test('runtime publication does not change the setup status in the sidebar', async (): Promise<void> => {
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValue({ ...stagedRuntime, published: true });
  show(async () => toolsResponse, 'tools', { getRuntime });
  const detail = element('article[aria-labelledby]');
  await afterPendingUpdates(() => expect(detail.textContent).toContain('Published'));
  const local = element('ul[aria-label="Connectors"] [aria-pressed="true"]');
  expect(local.textContent?.replace(/\s+/g, ' ').trim()).toBe(`${selected.name} Portable · Not configured`);
  expect(local.querySelector('.connector-meta')?.textContent).toBe('Portable · Not configured');
});

test('a Tools deep link loads declarations without configuration and keeps the tab when switching connectors', async (): Promise<void> => {
  const pending = Promise.withResolvers<PortableConnectorTools>();
  const loadInventory = vi.fn<LoadInventory>().mockReturnValue(pending.promise);
  const { getConfiguration, navigate } = show(loadInventory);
  expect(document.body.textContent).toContain('Loading tools');
  expect(getConfiguration).not.toHaveBeenCalled();
  expect(document.querySelector('article a[href*="access/permissions/connectors"]')).toBeNull();
  expect(element('a[href^="/admin/connectors?"]').getAttribute('href')).toBe('/admin/connectors?connector=other&capability=tools');
  await afterPendingUpdates(() => expect(loadInventory).toHaveBeenCalledExactlyOnceWith(selected.id, expect.any(AbortSignal)));
  expect(getConfiguration).not.toHaveBeenCalled();

  pending.resolve(toolsResponse);
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Find a record.'));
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
  const loadInventory = vi.fn<LoadInventory>().mockResolvedValue(toolsResponse);
  const { url, navigate } = show(loadInventory, 'prompts', { getRuntime: async () => stagedRuntime });
  await afterPendingUpdates(() => expect(capabilityLink('tools').querySelector('strong')?.textContent).toBe('1'));
  expect(capabilityLink('prompts').getAttribute('aria-current')).toBe('page');
  expect(capabilityLink('prompts').querySelector('strong')?.textContent).toBe('0');
  expect(document.body.textContent).toContain('Portable connectors do not support prompts.');
  expect(button('Save tools')).toBeUndefined();

  capabilityLink('tools').click();
  await afterPendingUpdates(() => expect(activationToggle()?.checked).toBe(false));
  const search = element<HTMLInputElement>('input[type="search"]');
  search.value = 'FIND A RECORD';
  search.dispatchEvent(new Event('input', { bubbles: true }));
  flipActivation();
  await afterPendingUpdates(() => expect(button('Save tools')?.disabled).toBe(false));

  capabilityLink('resources').click();
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Portable connectors do not support resources.'));
  expect(capabilityLink('resources').querySelector('strong')?.textContent).toBe('0');
  expect(url.searchParams.get('capability')).toBe('resources');
  expect(button('Save tools')).toBeUndefined();
  const secondButton = Array.from(document.querySelectorAll('button')).find((item) => item.textContent.includes(second.name));
  if (!secondButton) throw new Error('Missing second portable connector.');
  secondButton.click();
  expect(navigate).toHaveBeenCalledExactlyOnceWith('/admin/portable-connectors?connector=second&capability=resources');

  capabilityLink('tools').click();
  await afterPendingUpdates(() => expect(activationToggle()?.checked).toBe(true));
  expect(element<HTMLInputElement>('input[type="search"]').value).toBe('FIND A RECORD');
  expect(button('Save tools')?.disabled).toBe(false);
  expect(loadInventory).toHaveBeenCalledTimes(1);
});

test('paginates portable tools and resets the page when search changes', async (): Promise<void> => {
  const tools = Array.from({ length: 21 }, (_, index) => ({
    operation_name: `tool_${index + 1}`, description: `Description ${index + 1}`, input_schema: {}
  }));
  show(async () => ({ status: 'available', tools }));
  await afterPendingUpdates(() => expect(document.querySelectorAll('h4')).toHaveLength(20));
  expect(document.body.textContent).toContain('Showing tools 1–20 of 21 matches');
  press('Next');
  await afterPendingUpdates(() => expect(element('h4').textContent).toBe('tool_21'));
  expect(document.querySelectorAll('h4')).toHaveLength(1);
  expect(document.body.textContent).toContain('Showing tools 21 of 21 matches');
  const search = element<HTMLInputElement>('input[type="search"]');
  search.value = 'description 20';
  search.dispatchEvent(new Event('input', { bubbles: true }));
  await afterPendingUpdates(() => expect(element('h4').textContent).toBe('tool_20'));
  expect(document.body.textContent).toContain('Showing 1 of 21 tools');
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
  await afterPendingUpdates(() => expect(document.querySelector('dialog[open] form')).not.toBeNull());
}

test('the Configure action preserves the tools inventory and keeps the draft when the dialog is reopened', async (): Promise<void> => {
  const loadInventory = vi.fn<LoadInventory>().mockResolvedValue(toolsResponse);
  const { url, getConfiguration } = show(loadInventory, 'configuration');
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Find a record.'));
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
  await afterPendingUpdates(() => expect(document.querySelector('dialog')).toBeNull());
  expect(document.activeElement).toBe(button(`Open actions for ${selected.name}`));
  expect(url.searchParams.has('capability')).toBe(false);

  await openConfiguration();
  expect(element<HTMLInputElement>('dialog input[name="workspace"]').value).toBe('Unsaved workspace');
  expect(getConfiguration).toHaveBeenCalledTimes(1);
  expect(loadInventory).toHaveBeenCalledTimes(1);
});

test('unmounting aborts a deliberate diagnostic without writing configuration', async (): Promise<void> => {
  const pending = Promise.withResolvers<ConnectorConfigurationCheckResult>();
  const checkConfiguration = vi.fn<PortableConnectors['configuration']['validate']>().mockReturnValue(pending.promise);
  const getRuntime = async (): Promise<PortableConnectorRuntime> => stagedRuntime;
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>();
  const { configurationSelection, getConfiguration } = show(async () => toolsResponse, 'configuration', { getRuntime, checkConfiguration, replaceConfiguration });
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } });
  await openConfiguration();
  fill('dialog input[name="workspace"]', 'Draft');
  await tick();
  press('Check settings');
  expect(checkConfiguration).toHaveBeenCalledTimes(1);
  const signal = checkConfiguration.mock.calls[0][2];
  if (!component) throw new Error('Missing mounted workspace');
  await unmount(component);
  component = undefined;
  expect(configurationSelection.connectorId).toBeUndefined();
  expect(signal?.aborted).toBe(true);

  const next = show(async () => toolsResponse, 'configuration', { getRuntime }, second);
  next.getConfiguration.mockResolvedValue({
    ...unconfiguredConnector, connector: { ...submittedConnector, connector_id: second.id, name: second.name }
  });
  await openConfiguration(second);
  pending.resolve({ valid: true });
  await tick();
  expect(replaceConfiguration).not.toHaveBeenCalled();
});

test('edits the selected Portable connector without leaving its Tools deep link', async (): Promise<void> => {
  const get = vi.spyOn(ConnectorCapabilitiesRoute.prototype, 'get').mockResolvedValue({
    connector_kind: 'portable', connector_id: second.id,
    description: {
      connector_kind: 'portable', connector_id: second.id,
      base_description: 'Submitted search description', effective_description: 'Submitted search description',
      override: { state: 'system', revision: 0 }
    }
  });
  const { url, navigate, getConfiguration } = show(async () => toolsResponse, 'tools', {}, second);
  await openActions(second);
  press('Edit capability description');
  await afterPendingUpdates(() => expect(element<HTMLTextAreaElement>('dialog textarea[readonly]').value).toBe('Submitted search description'));

  expect(get).toHaveBeenCalledExactlyOnceWith('portable', second.id, ['description']);
  expect(element('dialog h2').textContent).toBe('Edit capability description');
  press('Close');
  await afterPendingUpdates(() => expect(document.querySelector('dialog')).toBeNull());
  expect(document.activeElement).toBe(button(`Open actions for ${second.name}`));
  expect(navigate).not.toHaveBeenCalled();
  expect(getConfiguration).not.toHaveBeenCalled();
  expect(url.searchParams.get('capability')).toBe('tools');
  expect(url.searchParams.get('connector')).toBe(second.id);
});

test('waits for runtime support, then saves once without a separate check', async (): Promise<void> => {
  const runtime = Promise.withResolvers<PortableConnectorRuntime>();
  const pending = Promise.withResolvers<typeof unconfiguredConnector>();
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockReturnValue(runtime.promise);
  const checkConfiguration = vi.fn<PortableConnectors['configuration']['validate']>();
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>().mockReturnValue(pending.promise);
  const { getConfiguration } = show(async () => toolsResponse, 'configuration', { getRuntime, checkConfiguration, replaceConfiguration });
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'preview' } });
  await openConfiguration();
  fill('dialog input[name="workspace"]', 'Unsaved');
  await tick();
  expect(dialogButton('Save configuration')?.disabled).toBe(true);
  expect(checkConfiguration).not.toHaveBeenCalled();

  runtime.resolve(stagedRuntime);
  await afterPendingUpdates(() => expect(dialogButton('Save configuration')?.disabled).toBe(false));
  press('Save configuration');
  element('dialog form').dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
  await tick();
  expect(element<HTMLButtonElement>('dialog form button[type="submit"]').disabled).toBe(true);
  expect(element<HTMLInputElement>('dialog input[name="workspace"]').readOnly).toBe(true);
  const draft = { expected_revision: unconfiguredConnector.revision, configuration: { workspace: 'Unsaved', mode: 'preview' } };
  expect(checkConfiguration).not.toHaveBeenCalled();
  pending.resolve({ ...unconfiguredConnector, configuration: draft.configuration });
  await afterPendingUpdates(() => expect(element('dialog form [role="status"]').textContent).toBe('Configuration saved.'));
  expect(replaceConfiguration).toHaveBeenCalledExactlyOnceWith(selected.id, { ...guards, ...draft, http_targets: {} }, expect.any(AbortSignal));
});

test('focuses an authored choice error and allows saving after an optional check', async (): Promise<void> => {
  const fieldMessages = { mode: 'Choose review mode.', undeclared: 'Undeclared message' };
  Object.setPrototypeOf(fieldMessages, { workspace: 'Inherited message' });
  const checkConfiguration = vi.fn<PortableConnectors['configuration']['validate']>()
    .mockResolvedValueOnce({ valid: false, message: 'The connector rejected this configuration.', field_messages: fieldMessages })
    .mockResolvedValue({ valid: true });
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>().mockImplementation(async (_id, { configuration = {} }) => ({ ...unconfiguredConnector, configuration }));
  const { getConfiguration } = show(async () => toolsResponse, 'configuration', { getRuntime: async () => stagedRuntime, checkConfiguration, replaceConfiguration });
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'preview' } });
  await openConfiguration();
  const workspace = fill('dialog input[name="workspace"]', 'Draft');
  const mode = element<HTMLButtonElement>('dialog [role="combobox"]');
  await tick();
  press('Check settings');
  await afterPendingUpdates(() => expect(document.activeElement).toBe(mode));
  expect(workspace.hasAttribute('aria-invalid')).toBe(false);
  expect(mode.getAttribute('aria-invalid')).toBe('true');
  expect(document.getElementById(mode.getAttribute('aria-describedby') ?? '')?.textContent).toBe('Choose review mode.');
  expect([...element('dialog form').querySelectorAll('[role="alert"]')].map((alert) => alert.textContent)).toEqual([
    'Choose review mode.', 'Nothing was saved.'
  ]);
  expect(workspace.value).toBe('Draft');
  expect(replaceConfiguration).not.toHaveBeenCalled();

  press('Save configuration');
  await afterPendingUpdates(() => expect(replaceConfiguration).toHaveBeenCalledOnce());
  expect(checkConfiguration.mock.calls.map(([, body]) => body.configuration)).toEqual([
    { workspace: 'Draft', mode: 'preview' }
  ]);
  expect(mode.hasAttribute('aria-invalid')).toBe(false);
});

test('reloads a stale configuration rejected during validation without saving', async (): Promise<void> => {
  const checkConfiguration = vi.fn<PortableConnectors['configuration']['validate']>()
    .mockRejectedValue(new HttpError(409, 'Conflict', { detail: { code: 'configuration_changed' } }));
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>();
  const { getConfiguration } = show(() => Promise.resolve(toolsResponse), 'configuration', {
    getRuntime: () => Promise.resolve(stagedRuntime), checkConfiguration, replaceConfiguration
  });
  getConfiguration
    .mockResolvedValueOnce({ ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } })
    .mockResolvedValue({ ...unconfiguredConnector, configuration: { workspace: 'Current', mode: 'review' } });
  await openConfiguration();
  fill('dialog input[name="workspace"]', 'Draft');
  await tick();
  press('Check settings');
  await afterPendingUpdates(() => expect(dialogButton('Reload configuration')).toBeDefined());
  press('Reload configuration');
  await afterPendingUpdates(() => expect(element<HTMLInputElement>('dialog input[name="workspace"]').value).toBe('Current'));
  expect(replaceConfiguration).not.toHaveBeenCalled();
});

test.each([
  { status: 422, message: 'Review the values and try again.' },
  { status: 409, message: 'Configuration check is unavailable.' },
  { status: 503, message: 'Configuration check is unavailable.' }
])('sanitizes transport failure $status: $message', async ({ status, message }): Promise<void> => {
  const checkConfiguration = vi.fn<PortableConnectors['configuration']['validate']>()
    .mockRejectedValue(new HttpError(status, 'Unsafe detail', { message: 'Unsafe response body' }));
  const { getConfiguration } = show(async () => toolsResponse, 'configuration', { getRuntime: async () => stagedRuntime, checkConfiguration });
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, configuration: { workspace: 'Stored', mode: 'review' } });
  await openConfiguration();
  fill('dialog input[name="workspace"]', 'Draft');
  await tick();
  press('Check settings');
  await afterPendingUpdates(() => expect(element('dialog[open] form [role="alert"]').textContent).toContain(message));
  expect(element('dialog form').textContent).not.toContain('Unsafe detail');
  expect(element('dialog form').textContent).not.toContain('Unsafe response body');
  expect(element<HTMLButtonElement>('dialog form button[type="submit"]').disabled).toBe(false);
});

test('a successful configuration save updates the configuration summary and refreshes separate readiness', async (): Promise<void> => {
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>()
    .mockResolvedValueOnce(stagedRuntime)
    .mockResolvedValueOnce({ ...stagedRuntime, ready: true, diagnostic: 'ready' });
  const configuration = { workspace: 'Changed', mode: 'review' };
  const persisted = { ...unconfiguredConnector, connector: { ...submittedConnector, configured: true }, configuration };
  const pending = Promise.withResolvers<typeof persisted>();
  const replaceConfiguration = vi.fn<PortableConnectors['configuration']['replace']>().mockReturnValue(pending.promise);
  const checkConfiguration = vi.fn<PortableConnectors['configuration']['validate']>().mockResolvedValue({ valid: true });
  const { getConfiguration } = show(async () => ({ status: 'unavailable' }), 'configuration', { getRuntime, replaceConfiguration, checkConfiguration });
  const sidebarMetadata = element('ul[aria-label="Connectors"] [aria-pressed="true"] .connector-meta');
  expect(sidebarMetadata.textContent).toBe('Portable · Not configured');
  getConfiguration.mockResolvedValue({ ...unconfiguredConnector, configuration: { ...configuration, workspace: 'Stored' } });
  await openConfiguration();
  await afterPendingUpdates(() => expect(element<HTMLInputElement>('form input[type="text"]').value).toBe('Stored'));
  expect(document.body.textContent).toContain('Runtime configuration has not passed a check yet');
  fill('dialog input[name="workspace"]', configuration.workspace);
  element('form').dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
  await afterPendingUpdates(() => expect(replaceConfiguration).toHaveBeenCalledOnce());
  expect(checkConfiguration).not.toHaveBeenCalled();
  pending.resolve(persisted);
  await afterPendingUpdates(() => expect(element('dialog[open]').textContent).toContain('Configuration saved.'));
  press('Close');
  await afterPendingUpdates(() => expect(document.querySelector('dialog')).toBeNull());
  expect(document.activeElement).toBe(button(`Open actions for ${selected.name}`));
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Runtime ready'));
  expect(getRuntime).toHaveBeenCalledTimes(2);
  const detail = element('article[aria-labelledby]');
  expect(detail.textContent).toContain('Configured');
  expect(detail.textContent).not.toContain('Not configured');
  expect(sidebarMetadata.textContent).toBe('Portable · Configured');
});

test.each([
  { response: { status: 'available', tools: [] }, message: 'No tools are reported' },
  { response: { status: 'unavailable' }, message: 'Tool inventory is unavailable' }
] satisfies { response: PortableConnectorTools; message: string }[])('renders $response.status inventory without inventing metadata', async ({ response, message }): Promise<void> => {
  show(async () => response);
  await afterPendingUpdates(() => expect(document.body.textContent).toContain(message));
  expect(document.querySelector('textarea, [role="alert"]')).toBeNull();
  expect(document.body.textContent).not.toMatch(/No parameters|description provided|Could not load/);
});

test('a read failure is distinct from unavailable inventory and can be retried', async (): Promise<void> => {
  const loadInventory = vi.fn<LoadInventory>()
    .mockRejectedValueOnce(new HttpError(503, 'Unavailable', null))
    .mockResolvedValue({ status: 'unavailable' });
  show(loadInventory);
  await afterPendingUpdates(() => expect(element('[role="alert"]').textContent).toContain('Could not load the portable connector tools.'));
  const retry = Array.from(document.querySelectorAll('button')).find((button) => button.textContent.trim() === 'Reload tools');
  if (!retry) throw new Error('Missing tools retry.');
  retry.click();
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Tool inventory is unavailable'));
  expect(loadInventory).toHaveBeenCalledTimes(2);
});

test('a connector removed after the workspace loaded is not empty or unavailable inventory', async (): Promise<void> => {
  show(async () => { throw new HttpError(404, 'Not Found', null); });
  await afterPendingUpdates(() => expect(element('[role="alert"]').textContent).toContain('This portable connector could not be found.'));
  expect(document.body.textContent).not.toMatch(/No tools|Tool inventory is unavailable|Reload tools/);
});

function button(name: string, scope: ParentNode = document): HTMLButtonElement | undefined {
  return Array.from(scope.querySelectorAll('button')).find((item) => (item.getAttribute('aria-label') ?? item.textContent?.trim()) === name);
}

function dialogButton(name: string): HTMLButtonElement | undefined {
  return button(name, element('dialog[open]'));
}

function press(name: string): void {
  const dialog = document.querySelector('dialog[open]');
  const control = (dialog && button(name, dialog)) || button(name);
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

test('only the selected row has a menu, with publication available once its runtime loads', async (): Promise<void> => {
  const runtime = Promise.withResolvers<PortableConnectorRuntime>();
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockReturnValue(runtime.promise);
  const change = vi.fn<ChangePublication>();
  const { url, navigate } = show(async () => toolsResponse, 'tools', { getRuntime, publication: { change } });
  await openActions();
  expect(button(`Open actions for ${second.name}`)).toBeUndefined();
  expect(button('Configure')).toBeDefined();
  expect(button('Edit capability description')).toBeDefined();
  expect(button('Delete')).toBeDefined();
  expect(button('Publish')).toBeUndefined();

  runtime.resolve(stagedRuntime);
  await afterPendingUpdates(() => expect(button('Publish')).toBeDefined());
  press(`Open actions for ${selected.name}`);
  await tick();
  expect(getRuntime).toHaveBeenCalledExactlyOnceWith(selected.id, expect.any(AbortSignal));

  await requestPublication('Publish');
  expect(change).not.toHaveBeenCalled();
  press('Cancel');
  await afterPendingUpdates(() => expect(document.activeElement).toBe(button(`Open actions for ${selected.name}`)));
  expect(document.querySelector('dialog')).toBeNull();
  expect(change).not.toHaveBeenCalled();
  expect(navigate).not.toHaveBeenCalled();
  expect(url.searchParams.get('connector')).toBe(selected.id);
  expect(url.searchParams.get('capability')).toBe('tools');
});

async function requestDeletion(): Promise<void> {
  await openActions();
  expect(button('Delete')?.getAttribute('role')).toBe('menuitem');
  press('Delete');
  await afterPendingUpdates(() => expect(dialogButton('Permanently delete connector')).toBeDefined());
}

test('canceling portable connector deletion keeps the selected connector and restores focus', async (): Promise<void> => {
  const { decide } = stubDeletionReview('portable', selected.id);
  const { navigate } = show(() => Promise.resolve(toolsResponse));
  await requestDeletion();
  press('Cancel deletion');
  await afterPendingUpdates(() => expect(document.activeElement).toBe(button(`Open actions for ${selected.name}`)));
  expect(fetch).toHaveBeenCalledWith(expect.stringMatching(/\/decision$/), expect.objectContaining({ method: 'POST' }));
  expect(decide).toHaveBeenCalledExactlyOnceWith({ decision: 'cancel' });
  expect(document.querySelector('dialog')).toBeNull();
  expect(element('ul[aria-label="Connectors"] [aria-pressed="true"]').textContent).toContain(selected.name);
  expect(navigate).not.toHaveBeenCalled();
});

test('reviewed deletion removes a configured portable connector and selects the next connector', async (): Promise<void> => {
  const { prepare, decide } = stubDeletionReview('portable', selected.id);
  const { navigate } = show(() => Promise.resolve(toolsResponse), 'tools', {}, { ...selected, configured: true });
  await requestDeletion();
  expect(prepare).toHaveBeenCalledExactlyOnceWith({ connector_kind: 'portable', connector_id: `portable:${selected.id}` });
  expect(decide).not.toHaveBeenCalled();
  expect(element('ul[aria-label="Connectors"] [aria-pressed="true"]').textContent).toContain('Portable · Configured');
  press('Permanently delete connector');
  await afterPendingUpdates(() => expect(navigate).toHaveBeenCalledExactlyOnceWith('/admin/portable-connectors?connector=second&capability=tools', { invalidateAll: true, replaceState: true }));
  expect(decide).toHaveBeenCalledExactlyOnceWith({ decision: 'approve' });
  expect(document.querySelector('dialog')).toBeNull();
  expect(document.querySelector('ul[aria-label="Connectors"]')?.textContent).not.toContain(selected.name);
});

test('returns to the prefixed portable workspace after removing its last connector', async (): Promise<void> => {
  stubDeletionReview('portable', selected.id);
  const { navigate } = show(() => Promise.resolve(toolsResponse), 'tools', {}, selected, [selected]);
  await requestDeletion();
  const resolve = vi.spyOn(paths, 'resolve').mockReturnValueOnce('/embedded/admin/portable-connectors');
  press('Permanently delete connector');
  await afterPendingUpdates(() => expect(navigate).toHaveBeenCalledExactlyOnceWith('/embedded/admin/portable-connectors', { invalidateAll: true, replaceState: true }));
  expect(resolve).toHaveBeenCalledWith('admin/portable-connectors');
});

test('a failed refresh reports the completed deletion and keeps the removed connector out of the list', async (): Promise<void> => {
  stubDeletionReview('portable', selected.id);
  const { navigate } = show(() => Promise.resolve(toolsResponse));
  navigate.mockRejectedValueOnce(new Error('Refresh failed'));
  await requestDeletion();
  press('Permanently delete connector');
  await afterPendingUpdates(() => expect(toastError).toHaveBeenCalledWith(expect.stringMatching(/deleted.*refresh/i)));
  expect(document.querySelector('ul[aria-label="Connectors"]')?.textContent).not.toContain(selected.name);
});

test('a connector with grants remains selected when review preparation is rejected', async (): Promise<void> => {
  const { prepare, decide } = stubDeletionReview('portable', selected.id);
  prepare.mockResolvedValueOnce(Response.json({ detail: { code: 'connector_has_grants' } }, { status: 409 }));
  const { navigate } = show(() => Promise.resolve(toolsResponse));
  await openActions();
  press('Delete');
  await afterPendingUpdates(() => expect(element('dialog[open] [role="alert"]').textContent).toContain('permission grants'));
  expect(dialogButton('Permanently delete connector')).toBeUndefined();
  expect(element('ul[aria-label="Connectors"] [aria-pressed="true"]').textContent).toContain(selected.name);
  expect(decide).not.toHaveBeenCalled();
  expect(navigate).not.toHaveBeenCalled();
});

test('updates publication and activation from returned state without leaving Tools or clearing the configuration draft', async (): Promise<void> => {
  const published: PortableConnectorRuntime = { ...stagedRuntime, published: true, ready: true, diagnostic: 'ready', can_publish: false };
  const enabled = { ...published, tools: [{ ...stagedTool, enabled: true, can_enable: false }] };
  const withdrawn: PortableConnectorRuntime = { ...enabled, published: false, supported: false, ready: false, diagnostic: 'unsupported_deployment' };
  const disabled = { ...withdrawn, tools: [{ ...stagedTool, can_enable: false }] };
  const change = publicationChange();
  const patch = vi.fn<Patch>().mockResolvedValueOnce(acknowledgment(enabled)).mockResolvedValueOnce(acknowledgment(disabled));
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(stagedRuntime).mockResolvedValueOnce(published).mockResolvedValueOnce(enabled).mockResolvedValueOnce(withdrawn).mockResolvedValueOnce(disabled);
  const { url, navigate } = show(async () => toolsResponse, 'tools', { getRuntime, publication: { change }, patch });
  const detail = element('article[aria-labelledby]');
  const sidebarMetadata = element('ul[aria-label="Connectors"] [aria-pressed="true"] .connector-meta');
  await afterPendingUpdates(() => expect(activationToggle()?.checked).toBe(false));
  expect(detail.textContent).toContain('Unpublished');
  expect(sidebarMetadata.textContent).toBe('Portable · Not configured');
  expect(button('Publish')).toBeUndefined();
  await openConfiguration();
  const workspace = element<HTMLInputElement>('dialog input[name="workspace"]');
  workspace.value = 'Unsaved workspace';
  workspace.dispatchEvent(new Event('input', { bubbles: true }));
  press('Close');
  await tick();

  const publish = await requestPublication('Publish');
  expect(change).not.toHaveBeenCalled();
  publish.click();
  await afterPendingUpdates(() => expect(document.activeElement).toBe(button(`Open actions for ${selected.name}`)));
  expect(detail.textContent).toContain('Published');
  expect(sidebarMetadata.textContent).toBe('Portable · Not configured');
  expect(activationToggle()?.checked).toBe(false);
  expect(change).toHaveBeenCalledExactlyOnceWith('portable', selected.id, 'publish', expect.any(AbortSignal));

  flipActivation();
  await afterPendingUpdates(() => expect(button('Save tools')?.disabled).toBe(false));
  expect(activationToggle()?.checked).toBe(true);
  flipActivation();
  await afterPendingUpdates(() => expect(button('Save tools')?.disabled).toBe(true));
  expect(activationToggle()?.checked).toBe(false);
  flipActivation();
  await afterPendingUpdates(() => expect(button('Save tools')?.disabled).toBe(false));
  expect(patch).not.toHaveBeenCalled();
  press('Save tools');
  await afterPendingUpdates(() => expect(detail.textContent).toContain('All tool changes saved'));
  expect(activationToggle()?.checked).toBe(true);
  expect(patch).toHaveBeenCalledExactlyOnceWith('portable', selected.id, { operations: [{ operation: 'set_capability_activation', capability_kind: 'tool', capability_key: 'lookup_record', activation_status: 'enabled' }] }, ['tools'], expect.any(AbortSignal));

  (await requestPublication('Unpublish')).click();
  await afterPendingUpdates(() => expect(detail.textContent).toContain('Runtime unsupported'));
  await openActions();
  expect(button('Publish')).toBeUndefined();
  expect(button('Unpublish')).toBeUndefined();
  expect(change).toHaveBeenLastCalledWith('portable', selected.id, 'unpublish', expect.any(AbortSignal));
  press(`Open actions for ${selected.name}`);
  await tick();
  flipActivation();
  await afterPendingUpdates(() => expect(button('Save tools')?.disabled).toBe(false));
  expect(activationToggle()?.checked).toBe(false);
  press('Save tools');
  await afterPendingUpdates(() => expect(activationToggle()).toBeNull());
  expect(patch).toHaveBeenLastCalledWith('portable', selected.id, { operations: [{ operation: 'set_capability_activation', capability_kind: 'tool', capability_key: 'lookup_record', activation_status: 'disabled' }] }, ['tools'], expect.any(AbortSignal));
  expect(navigate).not.toHaveBeenCalled();
  expect(url.searchParams.get('capability')).toBe('tools');
  expect(detail.textContent).toContain('Find a record.');
  await openConfiguration();
  expect(element<HTMLInputElement>('dialog input[name="workspace"]').value).toBe('Unsaved workspace');
});

test('does not confirm publication if authoritative runtime state changes the requested action', async (): Promise<void> => {
  const change = vi.fn<ChangePublication>();
  const enabled: PortableConnectorRuntime = { ...stagedRuntime, published: true, can_publish: false, tools: [{ ...stagedTool, enabled: true, can_enable: false }] };
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(stagedRuntime).mockResolvedValueOnce(enabled);
  const patch: Patch = async () => acknowledgment(enabled);
  show(async () => toolsResponse, 'tools', { getRuntime, publication: { change }, patch });
  const confirm = await requestPublication('Publish');
  flipActivation();
  await afterPendingUpdates(() => expect(button('Save tools')?.disabled).toBe(false));
  press('Save tools');
  await afterPendingUpdates(() => expect(element('article[aria-labelledby]').textContent).toContain('Published'));

  confirm.click();
  await afterPendingUpdates(() => expect(document.activeElement).toBe(button(`Open actions for ${selected.name}`)));
  expect(change).not.toHaveBeenCalled();
  expect(document.querySelector('dialog')).toBeNull();
  await openActions();
  expect(button('Publish')).toBeUndefined();
  expect(button('Unpublish')).toBeDefined();
});

test('unavailable inventory offers withdrawal without exposing tool controls', async (): Promise<void> => {
  const unsupported = { ...inactiveRuntime, published: true, tools: [] };
  const change = publicationChange();
  show(async () => ({ status: 'unavailable' }), 'tools', { getRuntime: vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(unsupported).mockResolvedValue({ ...unsupported, published: false }), publication: { change } });
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Tool inventory is unavailable'));
  expect(activationToggle()).toBeNull();
  expect(document.querySelector('input[type="search"]')).toBeNull();
  expect(document.querySelector('#invocation-lookup_record')).toBeNull();
  (await requestPublication('Unpublish')).click();
  expect(change).toHaveBeenCalledExactlyOnceWith('portable', selected.id, 'unpublish', expect.any(AbortSignal));
  await afterPendingUpdates(() => expect(element('article[aria-labelledby]').textContent).toContain('Unpublished'));
  await openActions();
  expect(button('Publish')).toBeUndefined();
  expect(button('Unpublish')).toBeUndefined();
  expect(activationToggle()).toBeNull();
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
  const patch = vi.fn<Patch>().mockResolvedValue(acknowledgment(saved));
  const change = vi.fn<ChangePublication>();
  show(async () => toolsResponse, 'tools', { getRuntime, patch, publication: { change } });
  await afterPendingUpdates(() => expect(invocationSelect().textContent).toContain('Direct'));
  expect(invocationSelect().disabled).toBe(false);
  expect(activationToggle()).toBeNull();
  await chooseInvocationMode('ask');
  await afterPendingUpdates(() => expect(invocationSelect().textContent).toContain('Ask for approval'));
  expect(patch).not.toHaveBeenCalled();
  press('Save tools');
  await afterPendingUpdates(() => expect(button('Save tools')?.disabled).toBe(true));
  expect(patch).toHaveBeenCalledExactlyOnceWith('portable', selected.id, { operations: [{ operation: 'set_capability_invocation_policy', capability_kind: 'tool', capability_key: stagedTool.operation_name, mode: 'ask', expected_revision: 0 }] }, ['tools'], expect.any(AbortSignal));
  expect(change).not.toHaveBeenCalled();
  expect(document.body.textContent).toContain('Ask requires an approval-capable MCP client and cannot run through execute_code.');
  expect(activationToggle()).toBeNull();
  expect(document.body.textContent).toContain('Unpublished');
});

test('saves a combined tool draft atomically and retries conflicts only on another explicit save', async (): Promise<void> => {
  const refresh = Promise.withResolvers<PortableConnectorRuntime>();
  const saved: PortableConnectorRuntime = { ...stagedRuntime, tools: [{ ...stagedTool, enabled: true, can_enable: false, invocation_mode: 'ask', policy_revision: 6 }] };
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(stagedRuntime).mockReturnValueOnce(refresh.promise).mockResolvedValueOnce(saved);
  const patch = vi.fn<Patch>().mockRejectedValueOnce(revisionConflict).mockResolvedValueOnce(acknowledgment(saved));
  show(async () => toolsResponse, 'tools', { getRuntime, patch });
  await afterPendingUpdates(() => expect(invocationSelect().textContent).toContain('Direct'));
  await chooseInvocationMode('ask');
  flipActivation();
  await afterPendingUpdates(() => expect(button('Save tools')?.disabled).toBe(false));
  expect(patch).not.toHaveBeenCalled();
  press('Save tools');
  element('section form').dispatchEvent(new SubmitEvent('submit', { bubbles: true, cancelable: true }));
  const change = { capability_kind: 'tool', capability_key: stagedTool.operation_name };
  const activation = { ...change, operation: 'set_capability_activation', activation_status: 'enabled' };
  const policy = { ...change, operation: 'set_capability_invocation_policy', mode: 'ask' };
  expect(patch).toHaveBeenCalledExactlyOnceWith('portable', selected.id, { operations: [activation, { ...policy, expected_revision: 0 }] }, ['tools'], expect.any(AbortSignal));
  await afterPendingUpdates(() => expect(getRuntime).toHaveBeenCalledTimes(2));
  expect(invocationSelect().disabled).toBe(true);
  expect(activationToggle()?.disabled).toBe(true);
  refresh.resolve({ ...stagedRuntime, tools: [{ ...stagedTool, policy_revision: 5 }] });
  await afterPendingUpdates(() => expect(element('[role="alert"]').textContent).toContain('Policy changed by another administrator'));
  expect(invocationSelect().textContent).toContain('Ask for approval');
  expect(activationToggle()?.checked).toBe(true);
  expect(patch).toHaveBeenCalledTimes(1);

  press('Save tools');
  await afterPendingUpdates(() => expect(button('Save tools')?.disabled).toBe(true));
  expect(patch).toHaveBeenNthCalledWith(2, 'portable', selected.id, { operations: [activation, { ...policy, expected_revision: 5 }] }, ['tools'], expect.any(AbortSignal));
  expect(document.querySelector('[role="alert"]')).toBeNull();
});

test('aborts policy conflict recovery when leaving the selected connector', async (): Promise<void> => {
  const refresh = Promise.withResolvers<PortableConnectorRuntime>();
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(stagedRuntime).mockReturnValueOnce(refresh.promise);
  const patch = vi.fn<Patch>().mockRejectedValueOnce(revisionConflict);
  show(async () => toolsResponse, 'tools', { getRuntime, patch });
  await afterPendingUpdates(() => expect(invocationSelect().textContent).toContain('Direct'));
  await chooseInvocationMode('ask');
  press('Save tools');
  await afterPendingUpdates(() => expect(getRuntime).toHaveBeenCalledTimes(2));
  if (!component) throw new Error('Missing portable workspace.');
  await unmount(component);
  show(async () => toolsResponse, 'tools', {}, second);
  expect(getRuntime.mock.calls[1][1].aborted).toBe(true);
  refresh.resolve(stagedRuntime);
  await afterPendingUpdates(() => expect(element('h2').textContent).toBe(second.name));
  expect(document.querySelector('#invocation-lookup_record')).toBeNull();
  expect(patch).toHaveBeenCalledTimes(1);
});

test.each([
  ['pinned_source_unavailable', 'Pinned connector source unavailable'],
  ['arbitrary provider reason', 'Could not save tool changes.']
] as const)('shows only host copy for eligibility conflict reason %s', async (reason, message): Promise<void> => {
  const patch = vi.fn<Patch>().mockRejectedValue(new HttpError(409, 'Raw status', {
    detail: { code: 'portable_runtime_not_eligible', reason, message: 'Raw provider output' }
  }));
  const runtime: PortableConnectorRuntime = { ...stagedRuntime, diagnostic: 'rejected' };
  show(async () => toolsResponse, 'tools', { getRuntime: async () => runtime, patch });
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Runtime configuration was rejected'));
  await chooseInvocationMode('ask');
  press('Save tools');

  await afterPendingUpdates(() => expect(element('[role="alert"]').textContent).toContain(message));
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
  const patch = vi.fn<Patch>();
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(stagedRuntime);
  if (outcome !== 'unconfirmed') {
    patch.mockResolvedValue(acknowledgment(saved));
    if (outcome === 'stale refresh') getRuntime.mockResolvedValueOnce(stagedRuntime);
    else getRuntime.mockRejectedValueOnce(new HttpError(404, 'Read failed', null));
  } else {
    patch.mockRejectedValue(new HttpError(503, 'Write result unknown', null));
  }
  getRuntime.mockResolvedValueOnce(saved);
  show(async () => toolsResponse, 'tools', { getRuntime, patch });
  await afterPendingUpdates(() => expect(invocationSelect().textContent).toContain('Direct'));
  await chooseInvocationMode('ask');
  press('Save tools');
  await afterPendingUpdates(() => expect(element('[role="alert"]').textContent).toContain(message));
  expect(button('Save tools')).toBeUndefined();
  press('Reload runtime');
  await afterPendingUpdates(() => expect(invocationSelect().textContent).toContain('Ask for approval'));
  expect(button('Save tools')?.disabled).toBe(true);
  expect(patch).toHaveBeenCalledTimes(1);
});

test('runtime failure leaves declarations and configuration available without offering mutations', async (): Promise<void> => {
  const getRuntime = vi.fn<PortableConnectors['getRuntime']>()
    .mockRejectedValueOnce(new HttpError(503, 'Unavailable', null))
    .mockResolvedValueOnce(stagedRuntime);
  show(async () => toolsResponse, 'tools', { getRuntime });
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Find a record.'));
  expect(element('[role="alert"]').textContent).toContain('Could not load the runtime state.');
  expect(document.querySelector('#invocation-lookup_record')).toBeNull();
  await openActions();
  expect(button('Publish')).toBeUndefined();
  expect(button('Unpublish')).toBeUndefined();
  expect(activationToggle()).toBeNull();
  press('Configure');
  await afterPendingUpdates(() => expect(document.querySelector('dialog[open] form')).not.toBeNull());
  press('Close');
  await afterPendingUpdates(() => expect(document.querySelector('dialog')).toBeNull());
  press('Reload runtime');
  await openActions();
  await afterPendingUpdates(() => expect(button('Publish')).toBeDefined());
  expect(getRuntime).toHaveBeenCalledTimes(2);
});

test.each([
  [new HttpError(409, 'Conflict', null), 'Could not change publication.', true],
  [new HttpError(503, 'Unavailable', null), 'Could not confirm the runtime change.', true],
  [new AuthenticationRequiredError(), 'Sign in again', false],
  [new HttpError(403, 'Forbidden', null), 'You do not have permission', false]
] as const)('does not apply a failed publication write: %s', async (error, message, retry): Promise<void> => {
  const pending = Promise.withResolvers<Awaited<ReturnType<ChangePublication>>>();
  const change = vi.fn<ChangePublication>().mockReturnValue(pending.promise);
  show(async () => toolsResponse, 'tools', { getRuntime: async () => stagedRuntime, publication: { change } });
  const confirm = await requestPublication('Publish');
  confirm.click();
  confirm.click();
  expect(change).toHaveBeenCalledTimes(1);
  await openActions();
  expect(element<HTMLButtonElement>('[role="menuitem"][aria-busy="true"]').disabled).toBe(true);
  expect(document.body.textContent).toContain('Unpublished');
  pending.reject(error);
  await afterPendingUpdates(() => expect(element('[role="alert"]').textContent).toContain(message));
  expect(button('Publish')).toBeUndefined();
  expect(button('Unpublish')).toBeUndefined();
  expect(activationToggle()).toBeNull();
  expect(Boolean(button('Reload runtime'))).toBe(retry);
  if (retry) expect(document.body.textContent).toContain('Unpublished');
  else expect(document.body.textContent).not.toContain('Unpublished');
  expect(document.body.textContent).toContain('Find a record.');
});

test('ignores a pending runtime write after changing selected connectors', async (): Promise<void> => {
  const pending = Promise.withResolvers<Awaited<ReturnType<ChangePublication>>>();
  const change = vi.fn<ChangePublication>().mockReturnValue(pending.promise);
  show(async () => toolsResponse, 'tools', { getRuntime: async () => stagedRuntime, publication: { change } });
  (await requestPublication('Publish')).click();
  const signal = change.mock.calls[0][3]!;
  if (!component) throw new Error('Missing portable workspace.');
  await unmount(component);
  show(async () => ({ status: 'unavailable' }), 'tools', {}, second);
  pending.resolve({ connector_id: selected.id, publication_status: 'published' });
  await afterPendingUpdates(() => expect(element('h2').textContent).toBe(second.name));
  expect(signal?.aborted).toBe(true);
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Unpublished'));
  expect(button('Unpublish')).toBeUndefined();
});

test.each([
  { name: 'unpublished', published: false, authoring_enabled: true },
  { name: 'authoring disabled', published: true, authoring_enabled: false },
  { name: 'no different shared head', published: true, authoring_enabled: true }
])('shows the active pin but offers no review when $name', async ({ published, authoring_enabled }): Promise<void> => {
  const applyRevision = vi.fn<PortableConnectors['applyRevision']>();
  const getRevisionStatus = vi.fn<PortableConnectors['getRevisionStatus']>().mockResolvedValue({
    active_revision_id: activeRevision, candidate_revision_id: null, published, authoring_enabled
  });
  show(async () => toolsResponse, 'tools', { getRevisionStatus, applyRevision });

  await afterPendingUpdates(() => expect(element(`code[title="${activeRevision}"]`).textContent).toBe('ab131e80'));
  expect(document.body.textContent).not.toContain('New revision available');
  expect(button('Review update')).toBeUndefined();
  expect(button('Apply revision')).toBeUndefined();
  expect(applyRevision).not.toHaveBeenCalled();
});

test('status errors keep live capabilities usable and reload only revision reads', async (): Promise<void> => {
  const pending = Promise.withResolvers<typeof availableRevision>();
  const getRevisionStatus = vi.fn<PortableConnectors['getRevisionStatus']>().mockReturnValueOnce(pending.promise).mockResolvedValueOnce(availableRevision);
  const loadInventory = vi.fn<LoadInventory>().mockResolvedValue(toolsResponse);
  const applyRevision = vi.fn<PortableConnectors['applyRevision']>();
  show(loadInventory, 'tools', { getRevisionStatus, applyRevision });
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Find a record.'));
  expect(document.body.textContent).toContain('Loading revision status');
  expect(button('Review update')).toBeUndefined();
  pending.reject(new HttpError(503, 'Secret service diagnostic', {}));
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Revision information is unavailable'));
  expect(document.body.textContent).not.toContain('Secret service diagnostic');
  press('Reload revision status');
  await afterPendingUpdates(() => expect(button('Review update')).toBeDefined());
  expect(loadInventory).toHaveBeenCalledTimes(1);
  expect(applyRevision).not.toHaveBeenCalled();
});

test('compares exact definitions in scoped tabs without changing the live capability or opening a write', async (): Promise<void> => {
  const inspectRevision = vi.fn<PortableConnectors['inspectRevision']>().mockResolvedValue(revisionReport);
  const applyRevision = vi.fn<PortableConnectors['applyRevision']>();
  const { url } = show(async () => toolsResponse, 'prompts', {
    getRevisionStatus: async () => availableRevision, inspectRevision, applyRevision
  });
  await afterPendingUpdates(() => expect(button('Review update')).toBeDefined());
  press('Review update');
  await afterPendingUpdates(() => expect(element('[role="tablist"]').textContent).toContain('1 changed'));

  expect(inspectRevision).toHaveBeenCalledExactlyOnceWith(selected.id, revisionPair, expect.any(AbortSignal));
  const live = element('nav[aria-label="Connector capabilities"]');
  expect(live.closest('[hidden], [inert]')).toBeNull();
  const review = element('dialog[open][aria-labelledby$="-review"]');
  expect(review.getAttribute('aria-modal')).toBe('true');
  expect(document.activeElement).toBe(element('dialog h2'));
  expect(review.textContent).toContain('Find a <b>localized</b> record.');
  expect(review.querySelector('b')).toBeNull();
  expect(review.textContent).toContain('existing workflows may need updates');
  press('Compare input schema for lookup_record');
  await tick();
  expect(element('pre').textContent).toContain('object');
  expect(review.querySelector('pre')?.closest('[hidden]')).toBeNull();
  expect(review.textContent).toContain('"language"');
  press('Compare output schema for lookup_record');
  expect(review.textContent).toContain('No output schema declared.');
  const tabs = [...review.querySelectorAll<HTMLButtonElement>('[role="tab"]')];
  expect(tabs.map((tab) => tab.getAttribute('aria-selected'))).toEqual(['true', 'false', 'false']);
  expect(new Set(tabs.map((tab) => tab.id)).size).toBe(3);
  for (const tab of tabs) expect(document.getElementById(tab.getAttribute('aria-controls') ?? '')?.getAttribute('aria-labelledby')).toBe(tab.id);
  tabs[0]?.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
  await tick();
  expect(tabs[1]?.getAttribute('aria-selected')).toBe('true');
  expect(document.activeElement).toBe(tabs[1]);
  expect(review.textContent).toContain('Portable connectors do not support prompts.');
  tabs[2]?.click();
  await tick();
  expect(review.textContent).toContain('Portable connectors do not support resources.');
  expect(review.textContent).toContain('The configuration schema is unchanged.');
  expect(url.searchParams.get('capability')).toBe('prompts');
  expect(applyRevision).not.toHaveBeenCalled();

  press('Close review');
  await afterPendingUpdates(() => expect(document.activeElement).toBe(button('Review update')));
  expect(review.isConnected).toBe(false);
  expect(element('nav[aria-label="Connector capabilities"]')).toBe(live);
  expect(live.querySelector('[aria-current="page"]')?.textContent).toContain('Prompts');
});

test('preserves every schema key from revision decoding through the before and after disclosures', async (): Promise<void> => {
  const before = { type: 'object', ['__proto__']: 'top-level keyword' };
  const after = {
    type: 'object',
    properties: { ['__proto__']: { type: 'string' } },
    examples: [{ ['__proto__']: ['text', false, null, 2] }]
  };
  const fields = [
    { field: 'input_schema', before, after },
    { field: 'output_schema', before: after, after: before }
  ];
  const payload: unknown = JSON.parse(JSON.stringify({
    ...revisionReport, tools: { ...revisionReport.tools, changed: [{ operation_name: 'lookup_record', fields }] }
  }));
  const report = portableRevisionReportSchema.parse(payload);
  expect(JSON.stringify(report.tools.changed[0]?.fields)).toBe(JSON.stringify(fields));

  show(async () => toolsResponse, 'tools', {
    getRevisionStatus: async () => availableRevision, inspectRevision: async () => report
  });
  await afterPendingUpdates(() => expect(button('Review update')).toBeDefined());
  press('Review update');
  await afterPendingUpdates(() => expect(button('Compare input schema for lookup_record')).toBeDefined());
  press('Compare input schema for lookup_record');
  await tick();
  const visibleSchemas = (): (string | null)[] => [...document.querySelectorAll('pre')]
    .filter((element) => !element.closest('[hidden]'))
    .map((element) => element.textContent);
  expect(visibleSchemas()).toEqual([JSON.stringify(before, null, 2), JSON.stringify(after, null, 2)]);
  press('Compare output schema for lookup_record');
  await tick();
  expect(visibleSchemas()).toEqual([before, after, after, before].map((schema) => JSON.stringify(schema, null, 2)));
});

test('explains why an unchanged configuration schema still blocks applying the candidate', async (): Promise<void> => {
  show(async () => toolsResponse, 'tools', {
    getRevisionStatus: async () => availableRevision,
    inspectRevision: async () => portableRevisionReportSchema.parse(unchangedRejectedRevisionReport)
  });
  await afterPendingUpdates(() => expect(button('Review update')).toBeDefined());
  press('Review update');
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('This revision cannot be applied'));
  expect(document.body.textContent).toContain('The configuration schema is unchanged, but the saved values do not match it.');
  expect(document.body.textContent).not.toContain('The configuration schema changed');
  expect(button('Apply revision')).toBeUndefined();
});

test('shows blocker explanations in unsupported panes and never offers an apply action', async (): Promise<void> => {
  const applyRevision = vi.fn<PortableConnectors['applyRevision']>();
  show(async () => toolsResponse, 'tools', {
    getRevisionStatus: async () => availableRevision, applyRevision,
    inspectRevision: async () => ({
      ...revisionReport,
      dependencies: revisionDependencies,
      tools: { added: ['replacement'], removed: ['obsolete'], changed: [] },
      configuration: { schema_changed: true, saved_configuration: 'rejected' },
      blockers: [{ code: 'operation_set_changed' }, { code: 'ask_policy', operation_name: 'lookup_record' }]
    })
  });
  await afterPendingUpdates(() => expect(button('Review update')).toBeDefined());
  press('Review update');
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('This revision cannot be applied'));
  expect(document.body.textContent).toContain('replacement');
  expect(document.body.textContent).toContain('obsolete');
  press('Prompts');
  await tick();
  expect(document.body.textContent).toContain('This tool uses the Ask invocation policy.');
  expect(document.querySelector('dialog input')).toBeNull();
  expect(document.body.textContent).toContain('the saved values cannot be retained unchanged');
  expect(button('Apply revision')).toBeUndefined();
  expect(applyRevision).not.toHaveBeenCalled();
});

test('warns when named operations give way to unrestricted relative GET and JSON POST requests', async (): Promise<void> => {
  const dependencies = { ...revisionDependencies, raw_http: true, operations: revisionDependencies.operations.filter((op) => !op.after) };
  show(() => Promise.resolve(toolsResponse), 'tools', {
    getRevisionStatus: () => Promise.resolve(availableRevision),
    inspectRevision: () => Promise.resolve({ ...revisionReport, dependencies })
  });
  await afterPendingUpdates(() => expect(button('Review update')).toBeDefined());
  press('Review update');
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('GET and JSON POST requests to any relative path'));
  expect(document.body.textContent).toContain('Removed HTTP operation: list_items');
});

test('displays retained OAuth2 approval separately from author scopes without credential fields', async (): Promise<void> => {
  const targets = [{
    target_id: 'search', description: 'Search', binding_exists: true, action: 'retain' as const, origin: httpOrigin, token_headers: {},
    authentication: 'oauth2' as const, scopes: ['read'], authentication_type: 'oauth2' as const,
    token_endpoint: 'https://issuer.example/token', approved_scopes: ['read', 'write']
  }];
  show(() => Promise.resolve(toolsResponse), 'tools', {
    getRevisionStatus: () => Promise.resolve(availableRevision),
    inspectRevision: () => Promise.resolve({ ...revisionReport, dependencies: { ...revisionDependencies, targets } })
  });
  await afterPendingUpdates(() => expect(button('Review update')).toBeDefined());
  press('Review update');
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Approved scopes: read write'));
  expect(document.body.textContent).toContain('Required scopes: read');
  expect(document.body.textContent).toContain('Token endpoint: https://issuer.example/token');
  expect(document.querySelector('dialog input[name="client_secret"]')).toBeNull();
});

test.each([false, true])('a pinned review confirms a destination with existing binding %s before applying', async (bindingExists): Promise<void> => {
  const targets = revisionDependencies.targets.filter(({ target_id }) => target_id === 'tracker')
    .map((target) => ({ ...target, binding_exists: bindingExists }));
  const applyRevision = vi.fn<PortableConnectors['applyRevision']>().mockResolvedValue(revisionReceipt);
  const inspectRevision = vi.fn<PortableConnectors['inspectRevision']>().mockResolvedValue({
    ...revisionReport, dependencies: { ...revisionDependencies, targets }
  });
  show(() => Promise.resolve(toolsResponse), 'tools', {
    getRevisionStatus: () => Promise.resolve(availableRevision), inspectRevision, applyRevision
  }, selected, [second, selected], { connector: selected.id, ...revisionPair, review_id: revisionDependencies.review_id });
  await afterPendingUpdates(() => expect(button('Apply revision')?.disabled).toBe(true));
  expect(element('dialog').textContent).toContain('Existing tools can behave differently');
  expect(inspectRevision).toHaveBeenCalledExactlyOnceWith(selected.id, revisionPair, expect.any(AbortSignal));
  fill('dialog input[name="origin"]', httpOrigin);
  await tick();
  press('Apply revision');
  await tick();
  const change = bindingExists ? 'Permanently replace the unavailable binding and discard its saved credentials. Use' : 'Configure';
  expect(element('dialog dialog').textContent).toContain(`tracker: ${change} ${httpOrigin} · No authentication`);
  press('Cancel');
  await tick();
  expect(applyRevision).not.toHaveBeenCalled();
  press('Apply revision');
  await tick();
  press('Approve and apply update');
  await afterPendingUpdates(() => expect(applyRevision).toHaveBeenCalledExactlyOnceWith(selected.id, {
    ...revisionPair, review_id: revisionDependencies.review_id,
    http_authentication: { tracker: { origin: httpOrigin, authentication_type: 'none' } }
  }, expect.any(AbortSignal)));
});

test('applies only fresh credentials for configured targets and discards them after a failed write without replay', async (): Promise<void> => {
  const applyRevision = vi.fn<PortableConnectors['applyRevision']>().mockRejectedValue(new HttpError(409, 'Conflict', {
    detail: { code: 'portable_revision_apply_state_changed', message: 'secret-key' }
  }));
  show(() => Promise.resolve(toolsResponse), 'tools', {
    getRevisionStatus: () => Promise.resolve(availableRevision), applyRevision,
    inspectRevision: () => Promise.resolve({ ...revisionReport, dependencies: revisionDependencies })
  });
  await afterPendingUpdates(() => expect(button('Review update')).toBeDefined());
  press('Review update');
  await afterPendingUpdates(() => expect(button('Apply revision')?.disabled).toBe(true));
  const review = element('dialog[open]');
  for (const text of [
    'Added HTTP operation: create_item', 'Changed HTTP operation: read_item', 'Removed HTTP operation: list_items',
    'Before: GET tracker/items/{id}', 'After: DELETE tracker/items/{id}', 'Changed fields: method, request encoding',
    'Retain search', 'Current: https://search.example · Bearer token', 'Remove archive', 'Current: https://old.example · No authentication',
    'Configure project', 'Previous: https://previous.example · Bearer token'
  ]) expect(review.textContent).toContain(text);
  expect(review.querySelectorAll('input[name="origin"]')).toHaveLength(2);
  const project = 'dialog input[id$="-project-origin"]';
  const key = 'dialog input[name="header_tokens.key"]';
  expect(element<HTMLInputElement>(project).value).toBe('');
  expect(element<HTMLInputElement>(key).readOnly).toBe(true);
  fill(project, 'https://project.example');
  fill('dialog input[id$="-tracker-origin"]', httpOrigin);
  await chooseBearer();
  fill('dialog input[name="bearer_token"]', 'fresh-bearer');
  const token = fill(key, 'discard');
  await tick();
  expect(token.type).toBe('password');
  fill(project, 'https://new.example/');
  await tick();
  expect(token.value).toBe('');
  fill(key, 'secret-key');
  await tick();
  expect(button('Apply revision')?.disabled).toBe(true);
  fill('dialog input[name="header_tokens.client"]', 'client-id');
  await tick();
  press('Apply revision');
  await tick();
  expect(review.textContent).not.toContain('secret-key');
  const confirmation = element('dialog dialog');
  expect(confirmation.textContent).toContain('archive: Permanently delete the binding for https://old.example');
  expect(confirmation.textContent).toContain('project: Permanently replace https://previous.example');
  expect(confirmation.textContent).toContain('Use https://new.example · Header token');
  expect(confirmation.textContent).toContain('search: Keep https://search.example · Bearer token');
  expect(applyRevision).not.toHaveBeenCalled();
  press('Approve and apply update');
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Inspect the current revision again'));
  expect(document.body.textContent).not.toContain('secret-key');
  expect(document.querySelector('dialog')).toBeNull();
  press('Review update');
  await afterPendingUpdates(() => expect(element<HTMLInputElement>(key).value).toBe(''));
  expect(button('Apply revision')?.disabled).toBe(true);
  expect(applyRevision).toHaveBeenCalledExactlyOnceWith(selected.id, {
    ...revisionPair, review_id: revisionDependencies.review_id,
    http_authentication: {
      project: { origin: 'https://new.example', authentication_type: 'header_token', header_tokens: { key: 'secret-key', client: 'client-id' } },
      tracker: { origin: httpOrigin, authentication_type: 'bearer', bearer_token: 'fresh-bearer' }
    }
  }, expect.any(AbortSignal));
});

test('cancels without writing, then upgrades once and rebases live data and staged tool changes in place', async (): Promise<void> => {
  const published = { ...stagedRuntime, published: true };
  const pending = Promise.withResolvers<typeof revisionReceipt>();
  const getRevisionStatus = vi.fn<PortableConnectors['getRevisionStatus']>().mockResolvedValueOnce(availableRevision).mockResolvedValue(appliedRevision);
  const loadInventory = vi.fn<LoadInventory>().mockResolvedValueOnce(toolsResponse).mockResolvedValue({
    status: 'available', tools: [{ operation_name: 'lookup_record', description: 'Find a localized record.', input_schema: {} }]
  });
  const applyRevision = vi.fn<PortableConnectors['applyRevision']>().mockReturnValue(pending.promise);
  const patch = vi.fn<Patch>();
  const updated = { ...submittedConnector, name: 'Localized connector', description: 'Updated connector description.' };
  const { getConfiguration, url, navigate } = show(loadInventory, 'tools', {
    inventory: { get: async () => updated }, getRuntime: async () => published,
    getRevisionStatus, inspectRevision: async () => revisionReport, applyRevision, patch
  });
  getConfiguration.mockResolvedValueOnce(unconfiguredConnector).mockResolvedValue({ ...unconfiguredConnector, connector: updated, fields: [] });
  await openConfiguration();
  press('Close');
  await tick();
  await afterPendingUpdates(() => expect(activationToggle()?.checked).toBe(false));
  flipActivation();
  const search = element<HTMLInputElement>('input[type="search"]');
  search.value = 'lookup';
  search.dispatchEvent(new Event('input', { bubbles: true }));

  press('Review update');
  await afterPendingUpdates(() => expect(button('Apply revision')).toBeDefined());
  press('Apply revision');
  await afterPendingUpdates(() => expect(document.activeElement).toBe(element('dialog [data-dialog-cancel]')));
  const confirmation = element('dialog[open][aria-labelledby$="-confirm"]');
  expect(confirmation.textContent).toContain(`Update ${selected.name}?`);
  expect(confirmation.textContent).toContain(`New revision ID: ${revisionPair.candidate_revision_id}`);
  expect(confirmation.textContent).toContain('The connector will stay published, and existing access permissions won’t change.');
  expect(confirmation.textContent).toContain('existing workflows may need updates');
  expect(applyRevision).not.toHaveBeenCalled();

  press('Cancel');
  await afterPendingUpdates(() => expect(document.activeElement).toBe(button('Apply revision')));
  expect(confirmation.isConnected).toBe(false);
  expect(element('dialog[open][aria-labelledby$="-review"]').contains(document.activeElement)).toBe(true);
  expect(applyRevision).not.toHaveBeenCalled();
  press('Apply revision');
  await tick();
  const apply = element<HTMLButtonElement>('dialog button[aria-label="Apply update"]');
  apply.click();
  apply.click();
  await tick();
  expect(apply.disabled).toBe(true);
  expect(element<HTMLButtonElement>('dialog [data-dialog-cancel]').disabled).toBe(true);
  expect(button('Close review')?.disabled).toBe(true);
  expect(applyRevision).toHaveBeenCalledExactlyOnceWith(selected.id, revisionPair, expect.any(AbortSignal));
  pending.resolve(revisionReceipt);

  await afterPendingUpdates(() => expect(document.activeElement?.textContent).toBe(updated.name));
  expect(document.querySelector('dialog')).toBeNull();
  expect(element(`code[title="${appliedRevision.active_revision_id}"]`).textContent).toBe('bb231e80');
  expect(document.body.textContent).toContain('Updated connector description.');
  expect(document.body.textContent).toContain('Find a localized record.');
  expect(search.value).toBe('lookup');
  expect(activationToggle()?.checked).toBe(true);
  expect(button('Save tools')?.disabled).toBe(false);
  expect(patch).not.toHaveBeenCalled();
  expect(navigate).not.toHaveBeenCalled();
  expect(url.searchParams.get('capability')).toBe('tools');
  await openConfiguration({ ...selected, name: updated.name });
  expect(getConfiguration).toHaveBeenCalledTimes(2);
  expect(element('dialog').textContent).toContain('No configuration fields.');
});

test('a local publication change invalidates a reviewed revision and reloads eligibility', async (): Promise<void> => {
  const published = { ...stagedRuntime, published: true };
  const getRevisionStatus = vi.fn<PortableConnectors['getRevisionStatus']>()
    .mockResolvedValueOnce(availableRevision)
    .mockResolvedValue({ ...availableRevision, published: false, candidate_revision_id: null });
  const change = publicationChange();
  const applyRevision = vi.fn<PortableConnectors['applyRevision']>();
  show(async () => toolsResponse, 'tools', {
    getRuntime: vi.fn<PortableConnectors['getRuntime']>().mockResolvedValueOnce(published).mockResolvedValue(stagedRuntime), getRevisionStatus, publication: { change }, applyRevision,
    inspectRevision: async () => revisionReport
  });
  await afterPendingUpdates(() => expect(button('Review update')).toBeDefined());
  press('Review update');
  await afterPendingUpdates(() => expect(button('Apply revision')).toBeDefined());
  const unpublish = await requestPublication('Unpublish');
  expect(button('Apply revision')?.disabled).toBe(true);
  unpublish.click();

  await afterPendingUpdates(() => expect(getRevisionStatus).toHaveBeenCalledTimes(2));
  expect(change).toHaveBeenCalledExactlyOnceWith('portable', selected.id, 'unpublish', expect.any(AbortSignal));
  expect(button('Apply revision')).toBeUndefined();
  expect(button('Review update')).toBeUndefined();
  expect(applyRevision).not.toHaveBeenCalled();
});

test('an implementation-only revision still offers an explicit apply action', async (): Promise<void> => {
  const applyRevision = vi.fn<PortableConnectors['applyRevision']>();
  show(async () => toolsResponse, 'tools', {
    getRevisionStatus: async () => availableRevision,
    inspectRevision: async () => ({ ...revisionReport, tools: { added: [], removed: [], changed: [] } }),
    applyRevision
  });
  await afterPendingUpdates(() => expect(button('Review update')).toBeDefined());
  press('Review update');
  await afterPendingUpdates(() => expect(button('Apply revision')).toBeDefined());
  expect(document.body.textContent).toContain('Applying this revision still replaces the live code.');
  expect(document.body.textContent).not.toContain('Tool schemas changed.');
  expect(applyRevision).not.toHaveBeenCalled();
});

test('Escape dismisses a pending review, restores trigger focus and drops its late response', async (): Promise<void> => {
  const pending = Promise.withResolvers<typeof revisionReport>();
  const inspectRevision = vi.fn<PortableConnectors['inspectRevision']>().mockReturnValue(pending.promise);
  show(async () => toolsResponse, 'tools', { getRevisionStatus: async () => availableRevision, inspectRevision });
  await afterPendingUpdates(() => expect(button('Review update')).toBeDefined());
  press('Review update');
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Loading revision comparison'));

  element('dialog[open]').dispatchEvent(new Event('cancel', { cancelable: true }));
  await afterPendingUpdates(() => expect(document.activeElement).toBe(button('Review update')));
  expect(inspectRevision.mock.calls[0]?.[2].aborted).toBe(true);
  pending.resolve(revisionReport);
  await pending.promise;
  await tick();

  expect(document.querySelector('dialog')).toBeNull();
  expect(button('Apply revision')).toBeUndefined();
});

test('selecting another connector closes pending review and cannot expose a late report', async (): Promise<void> => {
  const pending = Promise.withResolvers<typeof revisionReport>();
  const inspectRevision = vi.fn<PortableConnectors['inspectRevision']>().mockReturnValue(pending.promise);
  const applyRevision = vi.fn<PortableConnectors['applyRevision']>();
  const { navigate } = show(async () => toolsResponse, 'tools', {
    getRevisionStatus: async () => availableRevision, inspectRevision, applyRevision
  });
  await afterPendingUpdates(() => expect(button('Review update')).toBeDefined());
  press('Review update');
  await afterPendingUpdates(() => expect(document.body.textContent).toContain('Loading revision comparison'));
  const other = [...document.querySelectorAll('ul[aria-label="Connectors"] button')].find((item) => item.textContent?.includes(second.name));
  if (!other) throw new Error('Second Portable connector is not selectable.');
  (other as HTMLButtonElement).click();
  expect(inspectRevision.mock.calls[0]?.[2].aborted).toBe(true);
  if (!component) throw new Error('Missing portable workspace.');
  await unmount(component);
  show(async () => ({ status: 'unavailable' }), 'tools', {}, second);
  pending.resolve(revisionReport);

  await afterPendingUpdates(() => expect(element('h2').textContent).toBe(second.name));
  expect(navigate).toHaveBeenCalledTimes(1);
  expect(document.body.textContent).not.toContain('Loading revision comparison');
  expect(button('Apply revision')).toBeUndefined();
  expect(applyRevision).not.toHaveBeenCalled();
});
