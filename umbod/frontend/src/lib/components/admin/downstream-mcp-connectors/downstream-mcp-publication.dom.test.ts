import { publicationChange } from '#lib/admin/connector-publication.test-support.js';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { createRawSnippet, flushSync, mount, tick, unmount } from 'svelte';
import { goto } from '$app/navigation';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import * as adminApiModule from '#lib/admin/infrastructure/admin-api.js';
import { overviewFixture, readyFixture, setupFixture } from '#lib/admin/personal-mcp-servers/setup.test-support.js';
import { InMemoryPersonalServers } from '#lib/admin/personal-mcp-servers/in-memory.js';
import { policyFixture, serverFixture, summaryFixture } from '#lib/admin/personal-mcp-servers/fixtures.test-support.js';
import { HttpError, NetworkError } from '#lib/admin/infrastructure/transport.js';
import type { AvailableInventory } from '#lib/admin/connector-inventory.js';
import { stubDeletionReview } from '#lib/components/deletion-review/workspace.test-support.js';
import type { UnifiedConnectorRow } from '#lib/admin/unified-connectors.js';
import ConnectorWorkspaceFrame from '../connectors/ConnectorWorkspaceFrame.svelte';
import * as sidebarContext from '../connectors/connector-workspace-sidebar.svelte.js';
import DownstreamMcpWorkspace from './DownstreamMcpWorkspace.svelte';
import { DownstreamMcpMutationState } from './downstream-mcp-mutation-state.svelte';
import { DownstreamMcpWorkspaceState, type DownstreamMcpWorkspaceBundle } from './downstream-mcp-workspace-state.svelte';

const navigationPage = vi.hoisted(() => ({ data: { unifiedRows: [] as UnifiedConnectorRow[] }, shallow: null as { url: URL } | null }));
vi.mock('$app/state', () => ({ page: {
  data: navigationPage.data,
  url: new URL('http://localhost/admin/downstream-mcp-connectors?capability=tools'),
  get shallow(): { url: URL } | null { return navigationPage.shallow; }
} }));
vi.mock('$app/navigation', () => ({ goto: vi.fn(), refreshAll: vi.fn(), beforeNavigate: vi.fn() }));
const success = vi.hoisted(() => vi.fn());
vi.mock('#lib/components/feedback/index.js', () => ({ useToast: (): object => ({ success, error: vi.fn(), warning: vi.fn() }) }));

function grafanaBundle(published: boolean): DownstreamMcpWorkspaceBundle {
  return {
    mode: 'shared',
    connector: {
      connector_id: 'grafana', display_name: 'Grafana', tool_name_prefix: 'grafana', icon_url: '',
      capability_description: 'Grafana tools', base_capability_description: 'Grafana tools', effective_capability_description: 'Grafana tools',
      capability_description_override: { state: 'system', revision: 0 },
      endpoint_url: 'https://grafana.test/mcp', public_path: '/mcp/proxies/grafana', public_url: 'https://umbod.test/mcp/proxies/grafana',
      auth_mode: 'none', authorization_mode: 'shared', header_type: 'bearer', custom_header_name: null, credential_configured: false,
      publication_status: published ? 'published' : 'unpublished', health: { status: 'healthy', checked_at: '2026-01-01T00:00:00Z', reason: null }
    },
    catalog: {
      discovered_at: '2026-01-01T00:00:00Z',
      tools: [{ name: 'search_dashboards', title: 'Search dashboards', description: 'Find dashboards', input_schema: {}, output_schema: null, activation_status: 'enabled' }]
    },
    promptCatalog: { prompts: [] },
    resourceCatalog: { resources: [] }
  };
}

function button(label: string, scope: ParentNode = document): HTMLButtonElement {
  const result = Array.from(scope.querySelectorAll('button')).find((candidate) => candidate.textContent?.trim() === label || candidate.getAttribute('aria-label') === label);
  if (!result) throw new Error(`Button not found: ${label}`);
  return result;
}

type MutationApi = { list(): Promise<AvailableInventory<'downstream_mcp'>> } & adminApiModule.AdminApi['publication'];

function mutationApi(): { [Key in keyof MutationApi]: ReturnType<typeof vi.fn<MutationApi[Key]>> } {
  return {
    change: publicationChange(),
    list: vi.fn<MutationApi['list']>().mockResolvedValue({ status: 'available', connectors: [summaryFixture('remaining')] })
  };
}

let component: ReturnType<typeof mount> | undefined;
let frame: ReturnType<typeof mount> | undefined;
let ownedOperations: DownstreamMcpMutationState | undefined;

afterEach(async (): Promise<void> => {
  ownedOperations?.dispose();
  ownedOperations = undefined;
  if (component) await unmount(component);
  component = undefined;
  if (frame) await unmount(frame);
  frame = undefined;
  navigationPage.data.unifiedRows = [];
  document.body.replaceChildren();
  navigationPage.shallow = null;
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  vi.restoreAllMocks();
});

function renderWorkspace(published: boolean): { api: ReturnType<typeof mutationApi>; navigate: ReturnType<typeof vi.fn> } {
  const bundle = grafanaBundle(published);
  const api = mutationApi();
  const navigate = vi.fn();
  const operations = new DownstreamMcpMutationState({ publication: api, inventory: { listKind: api.list } }, navigate, navigate);
  ownedOperations = operations;
  const state = new DownstreamMcpWorkspaceState(undefined, undefined, bundle, undefined, undefined, undefined, undefined, undefined, operations);
  const target = document.createElement('div');
  document.body.append(target);
  component = mount(DownstreamMcpWorkspace, {
    target,
    props: { connectors: [bundle.connector], selected: bundle.connector, catalog: bundle.catalog, state }
  });
  flushSync();
  return { api, navigate };
}

test('links to an unconfigured SDK connector with its setup status in the sidebar', (): void => {
  const sdk: UnifiedConnectorRow = { kind: 'sdk', id: 'sdk', name: 'SDK connector', description: 'Looks up records', configured: false, ready: false, status: 'unconfigured', availableActions: ['configure'] };
  const state = new DownstreamMcpWorkspaceState();
  ownedOperations = state.operations;
  component = mount(DownstreamMcpWorkspace, {
    target: document.body,
    props: { connectors: [], state, unifiedRows: [sdk] }
  });
  const link = document.querySelector<HTMLAnchorElement>('ul[aria-label="Connectors"] a');
  expect(link?.getAttribute('href')).toBe('/admin/sdk-connectors?connector=sdk&capability=tools');
  expect(link?.textContent?.replace(/\s+/g, ' ').trim()).toBe(`${sdk.name} SDK · Unconfigured · Submitted via MCP`);
  expect(link?.querySelector('.connector-meta')?.textContent).toBe('SDK · Unconfigured · Submitted via MCP');
});

test('shallow capability navigation uses the selected connector URL rather than the last loaded page URL', async (): Promise<void> => {
  navigationPage.shallow = { url: new URL('http://localhost/admin/downstream-mcp-connectors?connector=grafana&capability=prompts') };
  vi.mocked(goto).mockResolvedValue(undefined);
  renderWorkspace(false);
  expect(document.querySelector('nav[aria-label="Connector capabilities"] a[aria-current="page"]')?.textContent).toContain('Prompts');
  const resources = document.querySelector<HTMLAnchorElement>('nav[aria-label="Connector capabilities"] a[href*="capability=resources"]');
  expect(resources).not.toBeNull();
  resources!.click();
  await tick();
  expect(goto).toHaveBeenCalledWith('/admin/downstream-mcp-connectors?connector=grafana&capability=resources', { shallow: true, state: {} });
});

test('keeps the detail header mounted while a newly selected MCP connector loads', async (): Promise<void> => {
  const first = grafanaBundle(true);
  const next = { ...first, connector: { ...first.connector, connector_id: 'svelte', display_name: 'Svelte MCP' } };
  const pending = Promise.withResolvers<DownstreamMcpWorkspaceBundle>();
  const connectors = [first.connector, next.connector];
  const state = new DownstreamMcpWorkspaceState(undefined, undefined, first, () => pending.promise, undefined, undefined, connectors);
  const target = document.createElement('div');
  document.body.append(target);
  component = mount(DownstreamMcpWorkspace, {
    target,
    props: { connectors, state, get selected() { return state.bundle?.connector; } }
  });
  await tick();
  const heading = target.querySelector<HTMLHeadingElement>('h2');
  expect(heading?.textContent).toBe('Grafana');
  const row = Array.from(target.querySelectorAll<HTMLButtonElement>('button[aria-pressed]')).find((candidate) => candidate.textContent?.includes('Svelte MCP'));
  expect(row).toBeInstanceOf(HTMLButtonElement);
  row?.click();
  await tick();

  expect(target.querySelector('h2')).toBe(heading);
  expect(heading?.textContent).toBe('Svelte MCP');
  expect(target.querySelector('nav[aria-label="Connector capabilities"]')).toBeNull();

  pending.resolve(next);
  await afterPendingUpdates(() => expect(target.querySelector('nav[aria-label="Connector capabilities"]')).not.toBeNull());
  expect(target.querySelector('h2')).toBe(heading);
  expect(heading?.textContent).toBe('Svelte MCP');
});

async function openConfirmation(label: string): Promise<HTMLElement> {
  button('Open actions for Grafana').click();
  await tick();
  button(label, document.querySelector('[role="menu"]')!).click();
  await tick();
  const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
  expect(dialog?.textContent).toContain(`${label} Grafana?`);
  if (!dialog) throw new Error('Publication confirmation is missing');
  return dialog;
}

async function renderPersonalWorkspace(validated: boolean = true, name: string = 'Personal server', published: boolean = false): Promise<{
  composite: adminApiModule.AdminApi;
  state: DownstreamMcpWorkspaceState;
  operations: DownstreamMcpMutationState;
  api: ReturnType<typeof mutationApi>;
  navigate: ReturnType<typeof vi.fn>;
}> {
  const connector = { ...serverFixture(), display_name: name, publication_status: published ? 'published' as const : 'unpublished' as const };
  const personalApi = new InMemoryPersonalServers([connector], [policyFixture()]);
  const composite = new adminApiModule.AdminApi({ request: vi.fn().mockRejectedValue(new Error('Unexpected transport request')) });
  vi.spyOn(composite.personalTools, 'get').mockResolvedValue({ connector_id: connector.connector_id, revision: 'unconfigured', tools: [], candidates: [] });
  vi.spyOn(composite.personalServers, 'get').mockImplementation((id) => personalApi.get(id));
  vi.spyOn(composite.personalServers, 'replacePolicy').mockImplementation((id, input) => personalApi.replacePolicy(id, input));
  if (validated) await personalApi.check('personal', { expected_revision: 'setup-1' });
  vi.spyOn(composite.personalServers, 'check').mockImplementation((id, input) => personalApi.check(id, input));
  vi.spyOn(adminApiModule, 'adminApi').mockReturnValue(composite);
  const bundle: DownstreamMcpWorkspaceBundle = { mode: 'personal', connector };
  const api = mutationApi();
  const navigate = vi.fn();
  const operations = new DownstreamMcpMutationState({ publication: api, inventory: { listKind: api.list } }, navigate, navigate);
  ownedOperations = operations;
  const state = new DownstreamMcpWorkspaceState(undefined, undefined, bundle, undefined, undefined, undefined, undefined, undefined, operations);
  const target = document.createElement('div');
  document.body.append(target);
  component = mount(DownstreamMcpWorkspace, {
    target, props: { connectors: [connector], selected: connector, state }
  });
  flushSync();
  await afterPendingUpdates(() => expect(state.personalSetup.pending).toBeNull());
  return { composite, state, operations, api, navigate };
}

async function beginPolicyReplacement(): Promise<HTMLDialogElement> {
  button('Open actions for Personal server').click();
  await tick();
  button('Edit', document.querySelector('[role="menu"]')!).click();
  await afterPendingUpdates(() => expect(document.querySelector<HTMLInputElement>('#personal-name')?.value).toBe('Personal server'));
  const scopes = document.querySelector<HTMLInputElement>('#personal-edit-scopes');
  if (!scopes) throw new Error('Requested scopes input is missing');
  scopes.value = 'records:read';
  scopes.dispatchEvent(new Event('input', { bubbles: true }));
  await tick();
  button('Review changes').click();
  await tick();
  button('Save settings').click();
  await tick();
  const dialog = document.querySelector('dialog');
  if (!dialog) throw new Error('Personal server editor is missing');
  return dialog;
}

describe('personal MCP editing from the action menu', (): void => {
  test('personal publication names the pending connector and discloses access details on demand', async (): Promise<void> => {
    const name = 'Records & reports';
    const { api } = await renderPersonalWorkspace(true, name);
    button(`Open actions for ${name}`).click();
    await tick();
    button('Publish', document.querySelector('[role="menu"]')!).click();
    await tick();
    const dialog = document.querySelector('dialog');
    if (!dialog) throw new Error('Publication confirmation is missing');
    expect(dialog.querySelector('h2')?.textContent).toBe('Publish connector?');
    expect(dialog.querySelector('.identity strong')?.textContent).toBe(name);
    expect(dialog.querySelector('small')?.textContent).toBe('Personal MCP connector');
    const notice = document.getElementById(dialog.getAttribute('aria-describedby') ?? '');
    expect(notice).not.toBeNull();
    expect(notice?.querySelector('strong')?.textContent).toBe('This changes who can use it');
    expect(notice?.querySelector('p')?.textContent).toBe('Groups with connector access can connect and discover tools. Only active tools with group permission can be used.');
    const disclosure = button('Access & setup details', dialog);
    const details = document.getElementById(disclosure.getAttribute('aria-controls') ?? '');
    if (!details) throw new Error('Access details panel is missing');
    expect(details.contains(notice)).toBe(false);
    expect(disclosure.getAttribute('aria-expanded')).toBe('false');
    expect(details.hidden).toBe(true);
    const explanation = details.querySelector('p');
    expect(explanation?.textContent).toBe('This does not make the connector available to everyone. Account authorization, owner enablement, and tool discovery remain separate steps.');
    expect(dialog.querySelector('[data-dialog-cancel]')).toBe(button('Cancel', dialog));
    expect(document.activeElement).toBe(button('Cancel', dialog));
    disclosure.click();
    await tick();
    expect(disclosure.getAttribute('aria-expanded')).toBe('true');
    expect(details.hidden).toBe(false);
    expect(details.querySelector('p')).toBe(explanation);
    expect(api.change).not.toHaveBeenCalled();
  });

  test.each(['Cancel', 'Close', 'Escape'] as const)('%s dismisses personal publication without publishing', async (dismissal): Promise<void> => {
    const { api, navigate } = await renderPersonalWorkspace();
    const trigger = button('Open actions for Personal server');
    trigger.click();
    await tick();
    button('Publish', document.querySelector('[role="menu"]')!).click();
    await tick();
    const dialog = document.querySelector('dialog');
    if (!dialog) throw new Error('Publication confirmation is missing');
    if (dismissal === 'Escape') {
      const cancel = new Event('cancel', { cancelable: true });
      dialog.dispatchEvent(cancel);
      expect(cancel.defaultPrevented).toBe(true);
    } else {
      button(dismissal, dialog).click();
    }
    await tick();
    expect(document.querySelector('dialog')).toBeNull();
    expect(api.change).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  test('personal unpublication retains generic confirmation', async (): Promise<void> => {
    const { api } = await renderPersonalWorkspace(true, 'Personal server', true);
    button('Open actions for Personal server').click();
    await tick();
    button('Unpublish', document.querySelector('[role="menu"]')!).click();
    await tick();
    const dialog = document.querySelector('dialog');
    if (!dialog) throw new Error('Mutation confirmation is missing');
    expect(dialog.querySelector('h2')?.textContent).toBe('Unpublish Personal server?');
    expect(dialog.textContent).toContain('After catalogue reload, withdrawal prevents new selection.');
    expect(dialog.querySelector('details, button[aria-expanded]')).toBeNull();
    expect(button('Unpublish', dialog).disabled).toBe(false);
    button('Cancel', dialog).click();
    await tick();
    expect(document.querySelector('dialog')).toBeNull();
    expect(api.change).not.toHaveBeenCalled();
  });

  test('unvalidated personal servers have no publication action', async (): Promise<void> => {
    const { api, composite } = await renderPersonalWorkspace(false);
    expect(document.querySelector('[aria-label="Personal OAuth setup"]')).toBeNull();
    expect(document.querySelector('dialog')).toBeNull();
    expect(document.querySelector('[aria-label="Managed by admins"]')?.textContent).toContain('Check required');
    expect(composite.personalServers.get).toHaveBeenCalledExactlyOnceWith('personal');
    expect(composite.personalServers.check).not.toHaveBeenCalled();
    button('Open actions for Personal server').click();
    await tick();
    const menu = document.querySelector('[role="menu"]');
    expect(menu).not.toBeNull();
    expect(menu?.textContent).not.toContain('Publish');
    expect(button('Edit', menu!).disabled).toBe(false);
    expect(button('Check configuration', menu!).disabled).toBe(false);
    expect(api.change).not.toHaveBeenCalled();
  });

  test('checks OAuth from the admin card and updates publication eligibility without reloading details', async (): Promise<void> => {
    const { composite, api } = await renderPersonalWorkspace(false);
    const article = document.querySelector('article');
    const adminCard = document.querySelector('[aria-label="Managed by admins"]');
    if (!adminCard) throw new Error('Admin card is missing');
    expect(adminCard.textContent).toContain('OAuth client');
    expect(adminCard.textContent).toContain('Requested scopes');
    const sidebarMetadata = document.querySelector('[aria-pressed="true"] .connector-meta');
    expect(sidebarMetadata?.textContent).toBe('MCP · Unpublished');
    button('Check configuration', adminCard).click();
    await tick();
    const dialog = document.querySelector('[role="dialog"]');
    if (!dialog) throw new Error('Configuration check dialog is missing');
    expect(document.querySelector('[role="menu"]')).toBeNull();
    expect(dialog.textContent).not.toContain('Discover settings');
    expect(dialog.textContent).not.toContain('Validate setup');
    await afterPendingUpdates(() => expect(adminCard.textContent).toContain('Configuration ready'));
    expect(sidebarMetadata?.textContent).toBe('MCP · Unpublished');
    expect(dialog.textContent).toContain('Configuration ready');
    expect(composite.personalServers.check).toHaveBeenCalledOnce();
    expect(api.change).not.toHaveBeenCalled();
    button('Close', dialog).click();
    await tick();
    expect(document.querySelector('dialog')).toBeNull();
    expect(document.querySelector('article')).toBe(article);
    expect(adminCard.textContent).toContain('User sign-in not tested');
    button('View check', adminCard).click();
    await tick();
    expect(composite.personalServers.check).toHaveBeenCalledOnce();
    button('Close', document.querySelector('dialog')!).click();
    await tick();
    expect(composite.personalServers.get).toHaveBeenCalledTimes(1);
    button('Open actions for Personal server').click();
    await tick();
    expect(button('Publish', document.querySelector('[role="menu"]')!).disabled).toBe(false);
  });

  test('explicit checks lead to publication confirmation without implicit repeats or stacked dialogs', async (): Promise<void> => {
    const { composite, api } = await renderPersonalWorkspace(false);
    const trigger = button('Open actions for Personal server');
    trigger.click();
    await tick();
    button('Check configuration', document.querySelector('[role="menu"]')!).click();
    await afterPendingUpdates(() => expect(document.body.textContent).toContain('Configuration ready'));
    expect(composite.personalServers.check).toHaveBeenCalledOnce();
    button('Publish', document.querySelector('dialog')!).click();
    await tick();
    expect(document.querySelectorAll('dialog')).toHaveLength(1);
    const confirmation = document.querySelector('dialog');
    expect(confirmation?.textContent).toContain('Publish connector?');
    expect(confirmation?.querySelector('.identity strong')?.textContent).toBe('Personal server');
    expect(api.change).not.toHaveBeenCalled();
    button('Cancel', confirmation!).click();
    await tick();
    expect(document.querySelector('dialog')).toBeNull();
    expect(document.activeElement).toBe(trigger);
    trigger.click();
    await tick();
    button('Check configuration', document.querySelector('[role="menu"]')!).click();
    await afterPendingUpdates(() => expect(document.body.textContent).toContain('Configuration ready'));
    expect(composite.personalServers.check).toHaveBeenCalledTimes(2);
    button('Publish', document.querySelector('dialog')!).click();
    await tick();
    button('Publish connector', document.querySelector('dialog')!).click();
    await afterPendingUpdates(() => expect(api.change).toHaveBeenCalledExactlyOnceWith('downstream_mcp', 'personal', 'publish'));
    await afterPendingUpdates(() => expect(document.querySelector('[aria-pressed="true"] .connector-meta')?.textContent).toBe('MCP · Published'));
    expect(document.querySelector('dialog')).toBeNull();
    vi.mocked(composite.personalServers.check).mockResolvedValueOnce({ ...readyFixture(), connector: { ...serverFixture(), publication_status: 'published' } });
    trigger.click();
    await tick();
    button('Check configuration', document.querySelector('[role="menu"]')!).click();
    await afterPendingUpdates(() => expect(document.querySelector('dialog')?.textContent).toContain('Configuration ready'));
    expect(button('Done', document.querySelector('dialog')!).disabled).toBe(false);
    expect(composite.personalServers.check).toHaveBeenCalledTimes(3);
    expect(composite.personalServers.get).toHaveBeenCalledOnce();
  });

  test.each([false, true])('a failed explicit check blocks publication even when previously validated=%s', async (validated): Promise<void> => {
    const { composite, api } = await renderPersonalWorkspace(validated);
    vi.mocked(composite.personalServers.check).mockRejectedValueOnce(new NetworkError(new Error('private-provider-response')));
    button('Open actions for Personal server').click();
    await tick();
    button('Check configuration', document.querySelector('[role="menu"]')!).click();
    await tick();
    const dialog = document.querySelector('[role="dialog"]');
    if (!dialog) throw new Error('Configuration check dialog is missing');
    await afterPendingUpdates(() => expect(dialog.textContent).toContain('Check result unavailable'));
    expect(composite.personalServers.check).toHaveBeenCalledOnce();
    expect(dialog.textContent).not.toContain('private-provider-response');
    expect(button('Refresh status', dialog).disabled).toBe(false);
    button('Close', dialog).click();
    await tick();
    button('Open actions for Personal server').click();
    await tick();
    expect(document.querySelector('[role="menu"]')?.textContent).not.toContain('Publish');
    expect(api.change).not.toHaveBeenCalled();
  });

  test('reviews a failed configuration without rerunning it and restores focus after editing', async (): Promise<void> => {
    const { composite } = await renderPersonalWorkspace(false);
    vi.mocked(composite.personalServers.check).mockResolvedValueOnce(overviewFixture('changes_required', setupFixture({ status: 'failed', checked_at: '2026-01-01T00:00:00Z', stage: 'discovery', reason: 'registration_unavailable' })));
    const trigger = button('Open actions for Personal server');
    trigger.click();
    await tick();
    button('Check configuration', document.querySelector('[role="menu"]')!).click();
    await tick();
    await afterPendingUpdates(() => expect(document.querySelector('dialog')?.textContent).toContain('Changes required'));
    button('Close', document.querySelector('dialog')!).click();
    await tick();
    const adminCard = document.querySelector('[aria-label="Managed by admins"]')!;
    expect(adminCard.textContent).toContain('Changes required');
    expect(adminCard.textContent).toContain('Automatic registration is unavailable');
    const review = button('Review check', adminCard);
    review.click();
    await tick();
    const setupDialog = document.querySelector('dialog')!;
    expect(composite.personalServers.check).toHaveBeenCalledOnce();
    button('Edit settings', setupDialog).click();
    await afterPendingUpdates(() => expect(document.querySelector<HTMLInputElement>('#personal-name')?.value).toBe('Personal server'));
    const editor = document.querySelector('[role="dialog"]');
    if (!editor) throw new Error('Personal editor is missing');
    expect(editor).not.toBe(setupDialog);
    button('Cancel', editor).click();
    await tick();
    expect(document.querySelector('dialog')).toBeNull();
    expect(document.activeElement).toBe(review);
  });

  test('validated personal publication reconciles in place without testing sign-in', async (): Promise<void> => {
    const { api, navigate } = await renderPersonalWorkspace();
    const workspace = document.querySelector('[aria-label="Connectors workspace"]');
    const personalGuidance = document.querySelector('[aria-label="Personal authorization"]');
    button('Open actions for Personal server').click();
    await tick();
    button('Publish', document.querySelector('[role="menu"]')!).click();
    await tick();
    const dialog = document.querySelector('[role="dialog"]');
    if (!dialog) throw new Error('Publication confirmation is missing');
    const confirm = button('Publish connector', dialog);
    confirm.click();
    confirm.click();
    await afterPendingUpdates(() => expect(api.change).toHaveBeenCalledExactlyOnceWith('downstream_mcp', 'personal', 'publish'));
    await afterPendingUpdates(() => expect(document.querySelector('[aria-pressed="true"] .connector-meta')?.textContent).toBe('MCP · Published'));
    expect(document.querySelector('[aria-label="Connectors workspace"]')).toBe(workspace);
    expect(document.querySelector('[aria-label="Personal authorization"]')).toBe(personalGuidance);
    expect(personalGuidance?.textContent).toContain('Configuration ready');
    expect(document.querySelector('[aria-label="Personal OAuth setup"]')).toBeNull();
    expect(navigate).not.toHaveBeenCalled();
  });
  test('keeps a pending policy replacement mounted and locked through window Escape and native cancel', async (): Promise<void> => {
    const { composite, operations, state, api } = await renderPersonalWorkspace();
    type Policy = Awaited<ReturnType<typeof composite.personalServers.replacePolicy>>;
    let complete!: (policy: Policy) => void;
    vi.mocked(composite.personalServers.replacePolicy).mockImplementation(() => new Promise<Policy>((resolve) => { complete = resolve; }));
    const dialog = await beginPolicyReplacement();

    expect(composite.personalServers.replacePolicy).toHaveBeenCalledOnce();
    expect(operations.locked).toBe(true);
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    await tick();
    expect(document.querySelector('dialog')).toBe(dialog);
    expect(state.modal).toBe('personal-edit');
    expect(operations.formLocked).toBe(true);

    const cancel = new Event('cancel', { cancelable: true });
    dialog.dispatchEvent(cancel);
    await tick();
    expect(cancel.defaultPrevented).toBe(true);
    expect(document.querySelectorAll('dialog')).toHaveLength(1);
    expect(document.querySelector('dialog')).toBe(dialog);
    expect(dialog.open).toBe(true);
    expect(operations.locked).toBe(true);
    button('Open actions for Personal server').click();
    await tick();
    const menu = document.querySelector('[role="menu"]');
    expect(menu).not.toBeNull();
    for (const label of ['Edit', 'Publish', 'Delete']) expect(button(label, menu!).disabled).toBe(true);
    expect(composite.personalServers.replacePolicy).toHaveBeenCalledOnce();
    expect(api.change).not.toHaveBeenCalled();

    const saved = readyFixture();
    saved.policy.revision = 'r2';
    saved.policy.requested_scopes = ['records:read'];
    if (saved.setup) saved.setup.policy_revision = 'r2';
    complete(saved);
    await afterPendingUpdates(() => expect(state.modal).toBe('personal-setup'));
    expect(state.personalSetup.policy?.revision).toBe('r2');
    expect(composite.personalServers.get).toHaveBeenCalledTimes(2);
    expect(composite.personalServers.check).not.toHaveBeenCalled();
    expect(operations.locked).toBe(false);
    expect(composite.personalServers.replacePolicy).toHaveBeenCalledOnce();
  });

  test('retains unknown-outcome blocking after closing the editor and offers reload without retrying', async (): Promise<void> => {
    const { composite, operations, api, navigate } = await renderPersonalWorkspace();
    let reject!: (error: Error) => void;
    vi.mocked(composite.personalServers.replacePolicy).mockImplementation(() => new Promise((_resolve, rejectReplacement) => { reject = rejectReplacement; }));
    const dialog = await beginPolicyReplacement();

    reject(new NetworkError(new Error('private replacement diagnostic')));
    await afterPendingUpdates(() => expect(dialog.querySelector('[role="alert"]')?.textContent).toContain('The outcome is unknown'));
    const message = dialog.querySelector('[role="alert"]')!.textContent;
    expect(operations.locked).toBe(true);
    button('Open actions for Personal server').click();
    await tick();
    const menu = document.querySelector('[role="menu"]');
    expect(menu).not.toBeNull();
    for (const label of ['Publish', 'Delete']) expect(button(label, menu!).disabled).toBe(true);

    button('Close', dialog).click();
    await tick();

    expect(document.querySelector('dialog')).toBeNull();
    expect(operations.formLocked).toBe(false);
    expect(operations.blocked).toBe(true);
    expect(operations.locked).toBe(true);
    expect(operations.message).toBe(message);
    expect(document.querySelector('[role="alert"]')?.textContent).toContain(message);
    expect(document.body.textContent).not.toContain('private replacement diagnostic');
    expect(document.querySelector('[role="menu"]')).toBeNull();
    expect(button('Reload servers').disabled).toBe(false);
    operations.request('publish', 'personal', 'Personal server');
    operations.requestDeletion('personal');
    expect(operations.pending).toBeNull();
    expect(operations.deletionId).toBeNull();
    expect(composite.personalServers.replacePolicy).toHaveBeenCalledOnce();
    expect(api.change).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();

    button('Reload servers').click();
    await tick();
    expect(navigate).toHaveBeenCalledExactlyOnceWith();
    expect(composite.personalServers.replacePolicy).toHaveBeenCalledOnce();
    expect(operations.blocked).toBe(true);
  });

  test('opens the selected personal server editor and dismisses it without changing the server', async (): Promise<void> => {
    const { composite, state } = await renderPersonalWorkspace();
    const { get, replacePolicy: replace } = composite.personalServers;
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    vi.mocked(get).mockClear();
    button('Open actions for Personal server').click();
    await tick();
    const menu = document.querySelector('[role="menu"]');
    expect(menu).not.toBeNull();
    expect(menu?.textContent).not.toContain('Configure');
    expect(button('Edit', menu!).disabled).toBe(false);
    button('Edit', menu!).click();
    await tick();

    await afterPendingUpdates(() => expect(document.querySelector<HTMLInputElement>('#personal-name')?.value).toBe('Personal server'));
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain('Edit MCP server with personal authorization');
    expect(document.querySelector('[role="menu"]')).toBeNull();
    expect(get).toHaveBeenCalledExactlyOnceWith('personal');

    button('Cancel', document.querySelector('[role="dialog"]')!).click();
    await tick();

    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(state.modal).toBeNull();
    expect(replace).not.toHaveBeenCalled();
    expect(document.querySelector('article')?.textContent).toContain('Personal server');
  });
});

async function openDeletionReview(name: string, label: string): Promise<HTMLButtonElement> {
  const trigger = button(`Open actions for ${name}`);
  trigger.click();
  await tick();
  button('Delete', document.querySelector('[role="menu"]')!).click();
  await afterPendingUpdates(() => expect(button(label).disabled).toBe(false));
  return trigger;
}

test('the persistent frame never restores a deleted connector while refreshing or after failure', async (): Promise<void> => {
  const id = 'grafana';
  const name = 'Grafana';
  const { decide } = stubDeletionReview('downstream_mcp', id);
  const inventory: UnifiedConnectorRow[] = [
    { kind: 'mcp', id, name, status: 'Unpublished' },
    { kind: 'sdk', id: 'peer', name: 'Peer', configured: true, ready: false, status: 'draft', availableActions: ['configure'], description: '' }
  ];
  navigationPage.data.unifiedRows = inventory;
  const sidebar = new sidebarContext.ConnectorWorkspaceSidebarState();
  vi.spyOn(sidebarContext, 'getConnectorWorkspaceSidebar').mockReturnValue(sidebar);
  frame = mount(ConnectorWorkspaceFrame, { target: document.body, props: {
    get active() { return sidebar.forInventory(inventory); },
    unifiedRows: inventory,
    capability: null,
    detail: createRawSnippet(() => ({ render: (): string => '<div></div>' }))
  } });
  const { api, navigate } = renderWorkspace(false);
  let failRefresh!: (reason: Error) => void;
  api.list.mockImplementationOnce(() => new Promise((_resolve, reject) => { failRefresh = reject; }));
  expect(document.querySelector('button[aria-pressed="true"]')?.textContent).toContain(name);
  await openDeletionReview(name, 'Permanently delete connector');
  button('Permanently delete connector').click();
  await afterPendingUpdates(() => expect(api.list).toHaveBeenCalledOnce());

  function assertDeletedRowAbsent(): void {
    const list = document.querySelector('ul[aria-label="Connectors"]');
    expect(list?.querySelector('a[href*="connector=peer"]')).toBeInstanceOf(HTMLAnchorElement);
    expect(list?.querySelector(`a[href*="connector=${id}"]`)).toBeNull();
    expect(list?.querySelector('button[aria-pressed]')).toBeNull();
    expect(document.querySelector('article')).toBeNull();
  }

  assertDeletedRowAbsent();
  failRefresh(new NetworkError(new Error('offline')));
  await afterPendingUpdates(() => expect(button('Reload servers').disabled).toBe(false));
  assertDeletedRowAbsent();
  expect(document.querySelector('[role="alert"]')?.textContent).toContain('was deleted');
  expect(decide).toHaveBeenCalledExactlyOnceWith({ decision: 'approve' });
  expect(navigate).not.toHaveBeenCalled();
});

describe.each([
  { id: 'personal', name: 'Personal server' },
  { id: 'grafana', name: 'Grafana' }
])('reviewed deletion of $name', ({ id, name }): void => {
  test.each(['approve', 'cancel'] as const)('%s uses one review of the selected connector', async (decision): Promise<void> => {
    const { prepare, decide } = stubDeletionReview('downstream_mcp', id);
    const { api, navigate } = id === 'personal' ? await renderPersonalWorkspace() : renderWorkspace(false);
    const label = decision === 'approve' ? 'Permanently delete connector' : 'Cancel deletion';
    const trigger = await openDeletionReview(name, label);
    expect(document.querySelectorAll('dialog')).toHaveLength(1);
    expect(prepare).toHaveBeenCalledExactlyOnceWith({ connector_kind: 'downstream_mcp', connector_id: id });
    expect(decide).not.toHaveBeenCalled();
    expect(api.list).not.toHaveBeenCalled();
    expect(ownedOperations?.locked).toBe(true);
    button(label).click();
    await afterPendingUpdates(() => expect(document.querySelector('dialog')).toBeNull());
    expect(decide).toHaveBeenCalledExactlyOnceWith({ decision });
    expect(api.change).not.toHaveBeenCalled();
    if (decision === 'approve') {
      expect(success).toHaveBeenCalled();
      expect(api.list).toHaveBeenCalledExactlyOnceWith('downstream_mcp');
      expect(navigate).toHaveBeenCalledExactlyOnceWith('remaining');
    } else {
      expect(success).not.toHaveBeenCalled();
      expect(api.list).not.toHaveBeenCalled();
      expect(navigate).not.toHaveBeenCalled();
      expect(fetch).toHaveBeenCalledWith(expect.stringMatching(/\/decision$/), expect.objectContaining({ method: 'POST' }));
      expect(ownedOperations?.locked).toBe(false);
      expect(document.querySelector('button[aria-pressed="true"]')?.textContent).toContain(name);
      expect(document.activeElement).toBe(trigger);
    }
  });
});

test('Refresh discovery submits the selected shared connector from the action menu', async (): Promise<void> => {
  renderWorkspace(false);
  button('Open actions for Grafana').click();
  await tick();

  const refresh = button('Refresh discovery');
  const form = refresh.form;
  if (!form) throw new Error('Expected a discovery refresh form');
  const submitted = vi.fn<(connectorId: FormDataEntryValue | null, submitter: HTMLElement | null) => void>();
  form.addEventListener('submit', (event): void => {
    event.preventDefault();
    event.stopImmediatePropagation();
    submitted(new FormData(form).get('connectorId'), event.submitter);
  }, { capture: true });

  refresh.click();

  expect(submitted).toHaveBeenCalledExactlyOnceWith('grafana', refresh);
});

describe('shared MCP publication from the action menu', (): void => {
  test.each([
    { label: 'Publish', published: false, action: 'publish', status: 'published' },
    { label: 'Unpublish', published: true, action: 'unpublish', status: 'unpublished' }
  ] as const)('dispatches $label exactly once after confirmation for a healthy discovered connector', async ({ label, published, action, status }): Promise<void> => {
    const { api, navigate } = renderWorkspace(published);
    const workspace = document.querySelector('[aria-label="Connectors workspace"]');
    const detail = document.querySelector('article');
    const search = document.querySelector<HTMLInputElement>('input[type="search"]')!;
    search.value = 'dashboards';
    search.dispatchEvent(new Event('input', { bubbles: true }));
    await tick();
    const dialog = await openConfirmation(label);
    expect(api.change).not.toHaveBeenCalled();
    expect(api.list).not.toHaveBeenCalled();
    expect(document.querySelector('[role="menu"]')).toBeNull();

    const confirm = button(label, dialog);
    confirm.click();
    confirm.click();
    await tick();

    expect(document.querySelector('[role="dialog"]')).toBeNull();
    await afterPendingUpdates(() => expect(document.querySelector('[aria-pressed="true"] .connector-meta')?.textContent).toBe(status === 'published' ? 'MCP · Published' : 'MCP · Unpublished'));
    expect(document.querySelector('[aria-label="Connectors workspace"]')).toBe(workspace);
    expect(document.querySelector('article')).toBe(detail);
    expect(document.querySelector('input[type="search"]')).toBe(search);
    expect(search.value).toBe('dashboards');
    expect(detail?.textContent).toContain(status === 'published' ? 'Published' : 'Unpublished');
    expect(navigate).not.toHaveBeenCalled();
    expect(api.change).toHaveBeenCalledExactlyOnceWith('downstream_mcp', 'grafana', action);

    expect(api.list).not.toHaveBeenCalled();
    button('Open actions for Grafana').click();
    await tick();
    expect(button(label === 'Publish' ? 'Unpublish' : 'Publish', document.querySelector('[role="menu"]')!).disabled).toBe(false);
  });

  test('cancelling publication never dispatches an operation', async (): Promise<void> => {
    const { api, navigate } = renderWorkspace(false);
    const dialog = await openConfirmation('Publish');

    button('Cancel', dialog).click();
    await tick();

    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(api.change).not.toHaveBeenCalled();
    expect(api.list).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  test('shows pending feedback and blocks competing mutations until publication completes', async (): Promise<void> => {
    const { api, navigate } = renderWorkspace(false);
    let complete!: (value: Awaited<ReturnType<MutationApi['change']>>) => void;
    api.change.mockImplementation(() => new Promise((resolve) => { complete = resolve; }));
    const dialog = await openConfirmation('Publish');

    button('Publish', dialog).click();
    await tick();

    expect(document.querySelector('[role="status"]')?.textContent).toContain('Updating MCP connector');
    expect(api.list).not.toHaveBeenCalled();
    button('Open actions for Grafana').click();
    await tick();
    const menu = document.querySelector('[role="menu"]')!;
    for (const label of ['Publish', 'Configure', 'Refresh discovery', 'Delete']) {
      expect(button(label, menu).disabled).toBe(true);
      button(label, menu).click();
    }
    await tick();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(api.change).toHaveBeenCalledExactlyOnceWith('downstream_mcp', 'grafana', 'publish');

    complete(grafanaBundle(true).connector);
    await afterPendingUpdates(() => expect(Array.from(document.querySelectorAll('[role="status"]')).some((status) => status.textContent?.includes('Updating MCP connector'))).toBe(false));
    expect(document.querySelector('[aria-pressed="true"] .connector-meta')?.textContent).toBe('MCP · Published');
    expect(document.querySelector('article')?.textContent).toContain('Published');
    expect(button('Unpublish', document.querySelector('[role="menu"]')!).disabled).toBe(false);
    expect(api.list).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  test.each([
    { error: new NetworkError(new Error('private diagnostic')), message: 'outcome is unknown' },
    { error: new HttpError(409, '', { detail: { code: 'public_tool_name_conflict', message: 'conflict', phase: 'publication', retryable: false, context: {} } }), message: 'Publication conflicts with an existing public tool name.' },
    { error: new HttpError(401, '', {}), message: 'Administration access was lost' }
  ])('presents publication errors without silently retrying', async ({ error, message }): Promise<void> => {
    const { api, navigate } = renderWorkspace(false);
    api.change.mockRejectedValue(error);
    const dialog = await openConfirmation('Publish');

    button('Publish', dialog).click();
    await tick();

    await afterPendingUpdates(() => expect(document.querySelector('[role="alert"]')?.textContent).toContain(message));
    expect(document.body.textContent).not.toContain('private diagnostic');
    expect(api.change).toHaveBeenCalledOnce();
    expect(api.list).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
    expect(document.querySelector('[role="status"]')).toBeNull();
  });
});
