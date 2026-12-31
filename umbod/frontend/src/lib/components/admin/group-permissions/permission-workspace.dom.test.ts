import { afterEach, beforeEach, expect, it, vi, type MockInstance } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import { SvelteMap } from 'svelte/reactivity';
import type { PermissionTargets, TargetExposureView, TargetFilesystemGrantView, TargetSkillGrantView } from '#lib/admin/permission-targets.js';
import type { PermissionUser, PermissionUserDirectory, PermissionUsers } from '#lib/admin/permission-users.js';
import type { AgentTokens } from '#lib/admin/agent-tokens/port.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { connectorDefaults } from './group-editor.test-support';
import { BrowserGroupPermissionsLoader } from './group-permissions-loader';
import { catalogue, permissionPickers } from './permission-catalogue.test-support.js';
import type { ListedDirectory, ManagedPresentation, PermissionPickers } from './target-pickers.js';
import { load as layoutLoad } from '../../../../routes/admin/access/permissions/+layout';
import { load as loadPage } from '../../../../routes/admin/access/permissions/load-permissions';
import Layout from './PermissionsLayoutHarness.test-support.svelte';

type Navigation = {
  to: { url: URL; route: { id: string } };
  type: 'popstate' | 'goto' | 'leave';
  willUnload: boolean;
  shallow: boolean;
  cancel(): void;
};

const mocks = vi.hoisted(() => ({
  beforeNavigate: vi.fn<(handler: (event: Navigation) => void) => void>(),
  goto: vi.fn<(path: string) => Promise<void>>(),
  searchUsers: vi.fn<PermissionUserDirectory['searchUsers']>(),
  getUser: vi.fn<PermissionUserDirectory['getUser']>(),
  services: vi.fn<ListedDirectory['list']>(),
  recipients: vi.fn<ListedDirectory['list']>(),
  catalogue: vi.fn<PermissionTargets['catalogue']>(),
  labels: vi.fn<ListedDirectory['labels']>(),
  list: vi.fn<AgentTokens['list']>(),
  listGroups: vi.fn<import('#lib/admin/infrastructure/admin-api.js').AdminApi['groups']['list']>(),
  filesystemGrants: vi.fn<PermissionTargets['filesystemGrants']>(),
  replaceFilesystemGrants: vi.fn<PermissionTargets['replaceFilesystemGrants']>(),
  toolExposure: vi.fn<PermissionTargets['toolExposure']>(),
  replaceToolExposure: vi.fn<PermissionTargets['replaceToolExposure']>(),
  skillGrants: vi.fn<PermissionTargets['skillGrants']>(),
  replaceSkillGrants: vi.fn<PermissionTargets['replaceSkillGrants']>(),
  connectorGrants: vi.fn<PermissionTargets['connectorGrants']>(),
  groupSkills: vi.fn(),
  current: vi.fn<() => URL>()
}));

vi.mock('./target-pickers.js', async (original): Promise<object> => {
  const registry = await original<typeof import('./target-pickers.js')>();
  const service: ManagedPresentation = {
    kind: 'service_test', heading: 'Services', label: 'Service',
    management: '/admin/access', emptyKey: 'services',
    valid: (id) => /^[a-f0-9]{32}$/.test(id),
    href: (tab, id) => `/admin/access/permissions/${tab}?${id === null ? 'services' : 'service_test=' + id}`,
    directory: () => ({ list: mocks.services, labels: mocks.labels })
  };
  const recipient: ManagedPresentation = {
    ...service, kind: 'recipient_test', heading: 'Recipients', label: 'Recipient', emptyKey: 'recipients',
    href: (tab, id) => `/admin/access/permissions/${tab}?${id === null ? 'recipients' : 'recipient_test=' + id}`,
    directory: () => ({ list: mocks.recipients, labels: mocks.labels })
  };
  return { ...registry, presentations: [...registry.presentations, service, recipient] };
});

vi.mock('$app/navigation', () => ({ beforeNavigate: mocks.beforeNavigate, goto: mocks.goto }));
vi.mock('$app/state', () => ({ page: {
  get url(): URL { return mocks.current(); }, state: {},
  data: { permissionGroups: [
    { group_id: 'team', instance_id: 'instance-team', label: 'Engineering', description: '', revision: 1 },
    { group_id: 'ops', instance_id: 'instance-ops', label: 'Operations', description: '', revision: 1 }
  ] }
} }));
vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({
  adminApi: (): object => ({
    agentTokens: mocks, groups: { list: mocks.listGroups }, permissionUsers: mocks, permissionTargets: mocks,
    skillSources: { list: () => Promise.resolve([]) }
  })
}));
vi.mock('#lib/components/feedback/index.js', () => ({ useToast: (): object => ({}) }));

const root = 'https://umbod.test/admin/access/permissions/';
const first = 'a'.repeat(32);
const second = 'b'.repeat(32);
const target = { kind: 'agent', target_id: first };
const reference = { name: 'review', source_id: '28e5381a-5e82-4caa-a404-67139d683335' };
const other = { ...reference, source_id: '70cb85e9-b187-4a1f-9014-3c0e67c04bd1' };
const groups = [{ group_id: 'op', instance_id: 'c'.repeat(32) }, { group_id: 'eng', instance_id: 'd'.repeat(32) }];
const snapshot: TargetSkillGrantView = {
  target, can_edit: true, etag: 'a'.repeat(64), enabled: false, requires_opt_in: true,
  direct: [reference], inherited: groups.map((group) => ({ ...group, skills: [reference] })), effective: [],
  items: [{ ...reference, source_label: 'One', description: 'First review' }, { ...other, source_label: 'Two', description: 'Other review' }]
};
const exposure: TargetExposureView = {
  target, can_edit: true, etag: 'a'.repeat(64), enabled: false, requires_opt_in: true,
  overrides: [
    { provider_key: 'connector:missing', mode: 'deferred' },
    { provider_key: 'connector:uploads', mode: 'code_mode' }
  ],
  providers: [
    { provider_key: 'connector:missing', display_name: 'connector:missing', default_mode: 'direct', available: false, direct_only: false, operations: [] },
    { provider_key: 'connector:reports', display_name: 'Reports', default_mode: 'code_mode', available: true, direct_only: false, operations: [
      { operation: 'export', mode: 'deferred', source: 'groups', direct_grant: true, groups: [
        { ...groups[1], mode: 'code_mode', inherited_default: true }, { ...groups[0], mode: 'deferred', inherited_default: false }
      ] },
      { operation: 'read', mode: 'code_mode', source: 'default', direct_grant: true, groups: [] }
    ] },
    { provider_key: 'connector:uploads', display_name: 'Uploads', default_mode: 'deferred', available: true, direct_only: true, operations: [
      { operation: 'upload', mode: 'direct', source: 'enforced_direct', direct_grant: true, groups: [] }
    ] }
  ]
};
const exposureGate = 'input[aria-label="Enable tool exposure overrides"]';
const reports = '[role="combobox"][aria-label="Tool exposure for Reports"]';
const inputs = new SvelteMap<string, string>();
const generations = new SvelteMap<string, PermissionPickers>();
let component: ReturnType<typeof mount> | undefined;

function render(query = '?agent=' + first, mode: 'configured' | 'local' = 'configured', tab = 'skills'): void {
  inputs.set('location', root + tab + query);
  inputs.set('account', 'original');
  component = mount(Layout, { target: document.body, props: {
    get account(): string { return inputs.get('account')!; }, mode,
    get permissionPickers(): PermissionPickers { return generations.get('current') ?? permissionPickers; }
  } });
  flushSync();
}

function allowed(path: string, type: Navigation['type']): boolean {
  const url = new URL(path, root);
  const cancel = vi.fn();
  const guard = mocks.beforeNavigate.mock.calls[0][0];
  guard({ type, to: { url, route: { id: url.pathname } }, willUnload: false, shallow: false, cancel });
  return !cancel.mock.calls.length;
}

function navigate(path: string, type: Navigation['type'] = 'popstate'): boolean {
  if (!allowed(path, type)) return false;
  inputs.set('location', new URL(path, root).href);
  return true;
}

function control<T extends HTMLElement>(selector: string): T {
  const node = document.querySelector<T>(selector);
  if (!node) throw new Error('Missing ' + selector);
  return node;
}

function click(selector: string): void {
  flushSync(() => control(selector).click());
}

const gate = 'input[aria-label="Enable Skills"]';
const save = 'button[aria-label="Save permissions"]';
const direct = 'input[aria-label="Direct grant for review from One"]';
const expand = 'button[aria-label="Skills for One"]';

beforeEach(() => {
  vi.resetAllMocks();
  mocks.catalogue.mockResolvedValue(catalogue);
  mocks.current.mockImplementation(() => new URL(inputs.get('location')!));
  mocks.goto.mockImplementation((path): Promise<void> => { navigate(path, 'goto'); return Promise.resolve(); });
  mocks.list.mockResolvedValue([first, second].map((id) => ({
    agent_id: id, credential_id: 'e'.repeat(32), display_name: id === first ? 'Writer' : 'Reader',
    status: 'active', expires_at: null, memberships: groups, stale_memberships: [], revision: 1
  })));
  mocks.listGroups.mockResolvedValue(groups.map((group, index) => ({ ...group, description: '', revision: 1, label: index ? 'Engineers' : 'Operators' })));
  mocks.toolExposure.mockImplementation((recipient) => Promise.resolve({ ...exposure, target: recipient }));
  mocks.skillGrants.mockImplementation((recipient) => Promise.resolve({ ...snapshot, target: recipient }));
  mocks.connectorGrants.mockImplementation((recipient) => Promise.resolve({ target: recipient, revision: 1, direct: [], inherited: [] }));
  targets = vi.spyOn(BrowserGroupPermissionsLoader.prototype, 'loadConnectorInventory').mockResolvedValue({ targets: [], summaries: [] });
});

afterEach(async () => {
  if (component) await unmount(component);
  component = undefined;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  inputs.clear();
  generations.clear();
  document.body.replaceChildren();
});

function button(label: string): HTMLButtonElement {
  const match = [...document.querySelectorAll('button')].find((item) => item.textContent?.trim() === label);
  if (!match) throw new Error('Missing button: ' + label);
  return match;
}

const groupAccess = 'input[aria-label="Access to Reports"]';
const operations = 'aside li:nth-child(2) button';

let targets: MockInstance<BrowserGroupPermissionsLoader['loadConnectorInventory']>;

function renderEngineering(): MockInstance<BrowserGroupPermissionsLoader['loadGroup']> {
  const detail = vi.spyOn(BrowserGroupPermissionsLoader.prototype, 'loadGroup').mockImplementation(({ group_id, target }) => Promise.resolve({
    groupId: group_id, groupInstance: target.target_id, connectorIds: [], capabilities: []
  }));
  targets.mockResolvedValue({
    targets: [{ ...connectorDefaults, id: 'reports', displayName: 'Reports', capabilities: [] }], summaries: []
  });
  render('?group=team', 'configured', 'connectors');
  return detail;
}

it('loads Operations exactly once only after the accepted group URL commits', async (): Promise<void> => {
  const confirm = vi.fn<() => boolean>().mockReturnValue(true);
  vi.stubGlobal('confirm', confirm);
  const navigation = Promise.withResolvers<void>();
  mocks.goto.mockReturnValueOnce(navigation.promise);
  const detail = renderEngineering();
  await vi.waitFor(() => expect(control(groupAccess)).toBeTruthy());
  click(groupAccess);
  click(operations);
  expect(mocks.goto).toHaveBeenCalledExactlyOnceWith('/admin/access/permissions/connectors?group=ops', expect.anything());
  expect(confirm).not.toHaveBeenCalled();
  const [path] = mocks.goto.mock.calls[0];
  expect(allowed(path, 'goto')).toBe(true);
  expect(confirm).toHaveBeenCalledOnce();
  await tick();
  expect(detail).toHaveBeenCalledExactlyOnceWith({ group_id: 'team', target: { kind: 'group', target_id: 'instance-team' } }, expect.any(AbortSignal));
  expect(targets).toHaveBeenCalledOnce();
  expect(control('.group-header h3').textContent).toBe('Engineering');
  expect(control<HTMLInputElement>(groupAccess).checked).toBe(true);
  inputs.set('location', new URL(path, root).href);
  navigation.resolve();
  await vi.waitFor(() => expect(control<HTMLInputElement>(groupAccess).checked).toBe(false));
  expect(control('.group-header h3').textContent).toBe('Operations');
  expect(detail.mock.calls.map(([group]) => group.group_id)).toEqual(['team', 'ops']);
  expect(targets).toHaveBeenCalledTimes(2);
  expect(mocks.groupSkills).not.toHaveBeenCalled();
  expect(mocks.list).not.toHaveBeenCalled();
  expect(confirm).toHaveBeenCalledOnce();
});

it.each(['declined', 'rejected', 'cancelled elsewhere'])('keeps the original group and draft if navigation is %s', async (outcome): Promise<void> => {
  const confirm = vi.fn<() => boolean>().mockReturnValue(outcome !== 'declined');
  vi.stubGlobal('confirm', confirm);
  mocks.goto.mockImplementationOnce((path): Promise<void> => {
    if (allowed(path, 'goto') && outcome === 'rejected') return Promise.reject(new Error('Navigation rejected'));
    return Promise.resolve();
  });
  const detail = renderEngineering();
  await vi.waitFor(() => expect(control(groupAccess)).toBeTruthy());
  click(groupAccess);
  click(operations);
  await tick();
  expect(confirm).toHaveBeenCalledOnce();
  expect(inputs.get('location')).toBe(root + 'connectors?group=team');
  expect(control('aside button[aria-current=true]').textContent).toContain('Engineering');
  expect(control<HTMLInputElement>(groupAccess).checked).toBe(true);
  expect(control<HTMLButtonElement>(save).disabled).toBe(false);
  expect(detail).toHaveBeenCalledExactlyOnceWith({ group_id: 'team', target: { kind: 'group', target_id: 'instance-team' } }, expect.any(AbortSignal));
  expect(targets).toHaveBeenCalledOnce();
});

it('does not reload or prompt on the same valid scope and confirms page departure once', async (): Promise<void> => {
  const confirm = vi.fn<() => boolean>().mockReturnValue(false);
  vi.stubGlobal('confirm', confirm);
  const detail = renderEngineering();
  click('aside li button');
  await vi.waitFor(() => expect(control(groupAccess)).toBeTruthy());
  click(groupAccess);
  click('aside li button');
  expect(mocks.goto).not.toHaveBeenCalled();
  expect(navigate('connectors?group=team&view=other#section')).toBe(true);
  await tick();
  expect(confirm).not.toHaveBeenCalled();
  expect(navigate('/admin/connectors')).toBe(false);
  expect(confirm).toHaveBeenCalledOnce();
  expect(control<HTMLInputElement>(groupAccess).checked).toBe(true);
  expect(detail).toHaveBeenCalledOnce();
});

it('leaves dirty document unload confirmation to the browser', async (): Promise<void> => {
  const confirm = vi.fn<() => boolean>();
  vi.stubGlobal('confirm', confirm);
  renderEngineering();
  await vi.waitFor(() => expect(control(groupAccess)).toBeTruthy());
  click(groupAccess);
  const cancel = vi.fn();
  const url = new URL('/admin/connectors', root);
  mocks.beforeNavigate.mock.calls[0][0]({ type: 'leave', to: { url, route: { id: url.pathname } }, willUnload: true, shallow: false, cancel });
  expect(cancel).toHaveBeenCalledOnce();
  expect(confirm).not.toHaveBeenCalled();
  expect(control<HTMLInputElement>(groupAccess).checked).toBe(true);
});

it.each(['?group=unknown', '?group=', '?group=team&group=ops'])('starts no group detail for %s', (query): void => {
  const detail = vi.spyOn(BrowserGroupPermissionsLoader.prototype, 'loadGroup');
  render(query, 'configured', 'connectors');
  expect(control('[role=alert]').textContent).toContain('unavailable');
  expect(detail).not.toHaveBeenCalled();
  expect(targets).not.toHaveBeenCalled();
});

const namespace: TargetFilesystemGrantView['namespaces'][number] = {
  namespace_id: reference.source_id, root_node_id: other.source_id, name: 'Reports', description: 'Shared reports',
  direct: 'none', effective: 'none',
  inherited: [{ ...groups[0], access: 'read' }, { ...groups[1], access: 'read_write' }]
};
const files: TargetFilesystemGrantView = {
  target, can_edit: true, requires_opt_in: true, enabled: false, node_share_control: true, node_shares_enabled: false, etag: snapshot.etag, namespaces: [namespace]
};
const sharesGate = 'input[aria-label="Allow file and folder shares"]';
const filesystemGate = 'input[aria-label="Enable Filesystem"]';
const readAccess = 'fieldset[aria-label="Direct access to Reports"] input[value="read"]';

const profile = { user_id: reference.source_id.replaceAll('-', ''), name: 'Sam' };
const namesake = { user_id: other.source_id.replaceAll('-', ''), name: 'Sam' };
const userTarget = { kind: 'user', target_id: profile.user_id };

function searchUsers(query: string): void {
  const input = control<HTMLInputElement>('aside input');
  input.value = query;
  flushSync(() => input.dispatchEvent(new Event('input', { bubbles: true })));
}

it('keeps only the latest profile search and selects duplicate names by ID rather than list position', async (): Promise<void> => {
  const stale = Promise.withResolvers<PermissionUsers>();
  const blank = { user_id: '98b11eac907848b78fabb41c5bfff719', name: '  ' };
  mocks.searchUsers.mockResolvedValueOnce({ users: [blank], has_more: true })
    .mockReturnValueOnce(stale.promise)
    .mockResolvedValue({ users: [profile, namesake], has_more: false });
  mocks.getUser.mockResolvedValue(namesake);
  render('?users', 'configured', 'connectors');
  await vi.waitFor(() => expect(control('aside li button').textContent).toContain(blank.user_id));
  expect(document.body.textContent).toContain('More matches available.');
  expect(mocks.getUser).not.toHaveBeenCalled();
  expect(mocks.connectorGrants).not.toHaveBeenCalled();
  searchUsers('S');
  searchUsers('Sam');
  await vi.waitFor(() => expect(control(operations).textContent).toContain(namesake.user_id));
  stale.resolve({ users: [blank], has_more: false });
  await tick();
  expect(control('aside li button').textContent).toContain(profile.user_id);
  expect(control(operations).textContent).toContain(namesake.user_id);
  expect(mocks.searchUsers.mock.calls.map(([query]) => query)).toEqual(['', 'S', 'Sam']);
  click(operations);
  await vi.waitFor(() => expect(mocks.connectorGrants).toHaveBeenCalledExactlyOnceWith({ kind: 'user', target_id: namesake.user_id }));
  expect(mocks.getUser).toHaveBeenCalledExactlyOnceWith(namesake.user_id, expect.any(AbortSignal));
  expect(mocks.list).not.toHaveBeenCalled();
  expect(mocks.listGroups).not.toHaveBeenCalled();
});

it('opens an exact user while search is pending and retains the namespace draft across searches', async (): Promise<void> => {
  const pending = Promise.withResolvers<PermissionUsers>();
  mocks.searchUsers.mockReturnValueOnce(pending.promise).mockResolvedValue({ users: [namesake], has_more: true });
  mocks.getUser.mockResolvedValue(profile);
  const view = { ...files, target: userTarget, requires_opt_in: false, enabled: true, node_share_control: false, node_shares_enabled: true,
    namespaces: [{ ...namespace, inherited: [] }] };
  mocks.filesystemGrants.mockResolvedValue(view);
  mocks.replaceFilesystemGrants.mockResolvedValue({ ...view, namespaces: [{ ...namespace, inherited: [], direct: 'read', effective: 'read' }] });
  render('?user=' + profile.user_id, 'configured', 'filesystem');
  await vi.waitFor(() => expect(document.querySelector(readAccess)).not.toBeNull());
  expect(document.body.textContent).toContain('Direct permissions only');
  expect(control('.group-header').textContent).toContain(profile.user_id);
  expect(document.querySelector([sharesGate, filesystemGate, 'a[href="/admin/access/agent-tokens"]'].join(','))).toBeNull();
  click(readAccess);
  searchUsers('Sam');
  await vi.waitFor(() => expect(control('aside li button').textContent).toContain(namesake.user_id));
  pending.reject(new Error('obsolete'));
  await tick();
  expect(control<HTMLInputElement>(readAccess).checked).toBe(true);
  expect(mocks.filesystemGrants).toHaveBeenCalledExactlyOnceWith(userTarget);
  click(save);
  await vi.waitFor(() => expect(mocks.replaceFilesystemGrants).toHaveBeenCalledExactlyOnceWith(userTarget, {
    expected_etag: files.etag, enabled: true, node_shares_enabled: true, direct: [{ namespace_id: namespace.namespace_id, access: 'read' }]
  }));
});

it('never opens the first search result after inaccessible exact links or stale account and target lookups', async (): Promise<void> => {
  const previous = Promise.withResolvers<PermissionUser>();
  const account = Promise.withResolvers<PermissionUser>();
  mocks.searchUsers.mockResolvedValue({ users: [profile], has_more: false });
  mocks.getUser.mockReturnValueOnce(previous.promise).mockReturnValueOnce(account.promise)
    .mockRejectedValueOnce(new HttpError(404, 'Not found', null));
  render('?user=' + profile.user_id);
  expect(navigate('skills?user=' + namesake.user_id)).toBe(true);
  await tick();
  inputs.set('account', 'new');
  await vi.waitFor(() => expect(control('[role=alert]').textContent).toContain('Couldn’t load'));
  previous.resolve(profile);
  account.resolve(namesake);
  await tick();
  expect(mocks.getUser).toHaveBeenCalledTimes(3);
  expect(mocks.skillGrants).not.toHaveBeenCalled();
  expect(document.querySelector('.group-header, form, [role=alert] a')).toBeNull();
  expect(control('aside li button').textContent).toContain(profile.user_id);
});

it('stages shares independently with Filesystem off and no namespaces', async (): Promise<void> => {
  const empty = { ...files, namespaces: [] };
  mocks.filesystemGrants.mockResolvedValueOnce(empty);
  mocks.replaceFilesystemGrants.mockResolvedValueOnce({ ...empty, node_shares_enabled: true });
  render('?agent=' + first, 'configured', 'filesystem');
  await vi.waitFor(() => expect(document.body.textContent).toContain('No shared namespaces'));
  const activation = control<HTMLInputElement>(filesystemGate).getAttribute('aria-describedby');
  const shares = control<HTMLInputElement>(sharesGate).getAttribute('aria-describedby');
  expect(document.getElementById(activation!)?.textContent).toContain('a private home and full access to files this account owns');
  expect(document.getElementById(activation!)?.textContent).toContain('Namespace write access includes file deletion');
  expect(document.body.textContent).toContain('Review existing grants before re-enabling Filesystem or item shares');
  expect(document.getElementById(shares!)?.textContent).toContain('existing group shares can allow deletion and sharing with others');
  expect(document.getElementById(shares!)?.textContent).toContain('take effect only when Filesystem is enabled');
  expect(control<HTMLInputElement>(sharesGate).checked).toBe(false);
  click(sharesGate);
  expect(control<HTMLButtonElement>(save).disabled).toBe(false);
  flushSync(() => button('Discard').click());
  expect(control<HTMLInputElement>(sharesGate).checked).toBe(false);
  expect(control<HTMLButtonElement>(save).disabled).toBe(true);
  click(sharesGate);
  click(save);
  await vi.waitFor(() => expect(document.querySelector('[aria-label="All changes saved"]')).not.toBeNull());
  expect(mocks.replaceFilesystemGrants).toHaveBeenCalledExactlyOnceWith(target, {
    expected_etag: files.etag, enabled: false, node_shares_enabled: true, direct: []
  });
  expect(control<HTMLInputElement>(sharesGate).checked).toBe(true);
  expect(control<HTMLInputElement>(filesystemGate).checked).toBe(false);
});

it('stages direct access while disabled, previews all group contributions and omits cleared grants', async (): Promise<void> => {
  mocks.filesystemGrants.mockResolvedValue(files);
  render('?agents', 'configured', 'filesystem');
  await vi.waitFor(() => expect(document.querySelector(readAccess)).not.toBeNull());
  expect(mocks.filesystemGrants).toHaveBeenCalledExactlyOnceWith(target);
  expect(control('nav a[href*="/filesystem"]').getAttribute('href')).toBe('/admin/access/permissions/filesystem?agent=' + first);
  expect(document.body.textContent).toContain('Operators: Read · Engineers: Read and write');
  click(readAccess);
  expect(document.body.textContent).toContain('Effective: None');
  const staged = { ...files, etag: 'b'.repeat(64), namespaces: [{ ...namespace, direct: 'read' as const }] };
  mocks.replaceFilesystemGrants.mockResolvedValueOnce(staged);
  click(save);
  await vi.waitFor(() => expect(document.querySelector('[role="status"][aria-label="All changes saved"]')).not.toBeNull());
  expect(mocks.replaceFilesystemGrants).toHaveBeenCalledExactlyOnceWith(target, {
    expected_etag: files.etag, enabled: false, node_shares_enabled: false, direct: [{ namespace_id: namespace.namespace_id, access: 'read' }]
  });
  click(filesystemGate);
  expect(document.body.textContent).toContain('Effective: Read and write');
  flushSync(() => button('Discard').click());
  expect(control<HTMLInputElement>(filesystemGate).checked).toBe(false);
  expect(control<HTMLInputElement>(readAccess).checked).toBe(true);
  click(filesystemGate);
  click('input[value="none"]');
  mocks.replaceFilesystemGrants.mockResolvedValueOnce({ ...files, enabled: true, namespaces: [{ ...namespace, effective: 'read_write' }] });
  click(save);
  await vi.waitFor(() => expect(document.querySelector('[role="status"][aria-label="All changes saved"]')).not.toBeNull());
  expect(mocks.replaceFilesystemGrants).toHaveBeenLastCalledWith(target, { expected_etag: staged.etag, enabled: true, node_shares_enabled: false, direct: [] });
  expect(document.body.textContent).toContain('Effective: Read and write');
});

it('keeps conflicting namespace drafts locked until reload and hides edits when the server withdraws access', async (): Promise<void> => {
  mocks.filesystemGrants.mockResolvedValueOnce(files).mockResolvedValueOnce({ ...files, can_edit: false });
  mocks.replaceFilesystemGrants.mockRejectedValueOnce(new HttpError(409, 'Conflict', null));
  render('?agent=' + first, 'configured', 'filesystem');
  await vi.waitFor(() => expect(document.querySelector(readAccess)).not.toBeNull());
  click(readAccess);
  click(sharesGate);
  click(save);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Filesystem access or memberships changed'));
  expect(control<HTMLInputElement>(sharesGate).checked).toBe(true);
  expect(control<HTMLInputElement>(sharesGate).disabled).toBe(true);
  expect(control<HTMLInputElement>(readAccess).checked).toBe(true);
  expect(control<HTMLButtonElement>(save).disabled).toBe(true);
  flushSync(() => button('Discard and reload').click());
  await vi.waitFor(() => expect(document.body.textContent).toContain('Read-only'));
  expect(document.body.textContent).toContain('Direct: None');
  expect(document.body.textContent).toContain('Allow file and folder shares');
  expect(document.querySelector([readAccess, filesystemGate, sharesGate, save].join(','))).toBeNull();
});

it('rejects mismatched identities and fences late namespace loads across target changes', async (): Promise<void> => {
  const pending = Promise.withResolvers<TargetFilesystemGrantView>();
  mocks.filesystemGrants.mockReturnValueOnce(pending.promise).mockResolvedValueOnce(files);
  render('?agent=' + first, 'configured', 'filesystem');
  await vi.waitFor(() => expect(mocks.filesystemGrants).toHaveBeenCalledWith(target));
  expect(navigate('filesystem?agent=' + second)).toBe(true);
  await vi.waitFor(() => expect(document.body.textContent).toContain('This permission target is unavailable.'));
  expect(mocks.filesystemGrants).toHaveBeenLastCalledWith({ ...target, target_id: second });
  pending.resolve(files);
  await pending.promise;
  await tick();
  expect(document.querySelector([readAccess, filesystemGate, save].join(','))).toBeNull();
  expect(document.body.textContent).not.toContain('Shared reports');
});

it('guards filesystem drafts and ignores a pending save after account replacement', async (): Promise<void> => {
  const confirm = vi.fn<() => boolean>().mockReturnValue(false);
  vi.stubGlobal('confirm', confirm);
  mocks.filesystemGrants.mockResolvedValueOnce(files).mockResolvedValueOnce({ ...files, namespaces: [] });
  const pending = Promise.withResolvers<TargetFilesystemGrantView>();
  mocks.replaceFilesystemGrants.mockReturnValueOnce(pending.promise);
  render('?agent=' + first, 'configured', 'filesystem');
  await vi.waitFor(() => expect(document.querySelector(readAccess)).not.toBeNull());
  click(sharesGate);
  expect(navigate('filesystem?agent=' + second)).toBe(false);
  expect(navigate('skills?agent=' + first)).toBe(false);
  click(save);
  expect(navigate('filesystem?group=team')).toBe(false);
  expect(confirm).toHaveBeenCalledTimes(2);
  inputs.set('account', 'another');
  await vi.waitFor(() => expect(document.body.textContent).toContain('No shared namespaces'));
  pending.resolve({ ...files, node_shares_enabled: true });
  await pending.promise;
  await tick();
  expect(document.querySelector(readAccess)).toBeNull();
  expect(control<HTMLInputElement>(sharesGate).checked).toBe(false);
});

it('redirects an unsupported bookmark to the first eligible category with its exact selection', async (): Promise<void> => {
  const query = '?service_test=' + second;
  const url = new URL('connectors' + query, root);
  const layout = await layoutLoad({ fetch: vi.fn(), parent: vi.fn() });
  await expect(loadPage({ url, fetch: vi.fn(), parent: vi.fn().mockResolvedValue(layout) })).rejects.toMatchObject({
    status: 307, location: '/admin/access/permissions/skills' + query
  });
  expect(mocks.list).not.toHaveBeenCalled();
  expect(mocks.services).not.toHaveBeenCalled();
});

it('saves and reopens the service editor using the policy bound by the permissions layout', async (): Promise<void> => {
  const { permissionPickers } = await layoutLoad({ fetch: vi.fn(), parent: vi.fn() });
  generations.set('current', permissionPickers);
  const service = { kind: 'service_test', target_id: first };
  const saved = { ...snapshot, target: service, enabled: true, direct: [], effective: [reference] };
  mocks.services.mockResolvedValue([{ id: first, label: 'Scheduler', description: '', issue: null }]);
  mocks.labels.mockResolvedValue(() => 'Service owners');
  mocks.replaceSkillGrants.mockResolvedValueOnce(saved);
  render('?service_test=' + first);
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).checked).toBe(false));
  click(expand);
  click(gate);
  click(direct);
  click(save);
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).disabled).toBe(false));
  expect(mocks.replaceSkillGrants).toHaveBeenCalledExactlyOnceWith(service, {
    expected_etag: snapshot.etag, enabled: true, direct: []
  });
  expect(navigate('connectors?agent=' + first)).toBe(true);
  await vi.waitFor(() => expect(mocks.connectorGrants).toHaveBeenCalledExactlyOnceWith(target));
  mocks.skillGrants.mockResolvedValueOnce(saved);
  expect(navigate('skills?service_test=' + first)).toBe(true);
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).checked).toBe(true));
  click(expand);
  expect(control<HTMLInputElement>(direct).checked).toBe(false);
  expect(document.body.textContent).toContain('Effective · Inherited from Service owners');
  expect(mocks.skillGrants.mock.calls).toEqual([[service], [service]]);
  expect(mocks.catalogue).toHaveBeenCalledOnce();
});

it('follows changes in share control from custom recipient saves and conflict reloads', async (): Promise<void> => {
  const layout = await layoutLoad({ fetch: vi.fn(), parent: vi.fn() });
  generations.set('current', layout.permissionPickers);
  mocks.recipients.mockResolvedValue([{ id: first, label: 'Archive', description: '', issue: null }]);
  mocks.labels.mockResolvedValue(({ group_id }) => group_id);
  const recipient = { kind: 'recipient_test', target_id: first };
  const initial = {
    ...files, target: recipient, enabled: true, requires_opt_in: false, node_shares_enabled: true,
    namespaces: [{ ...namespace, inherited: [] }]
  };
  const saved = {
    ...initial, etag: 'b'.repeat(64), node_share_control: false,
    namespaces: [{ ...namespace, inherited: [], direct: 'read' as const, effective: 'read' as const }]
  };
  mocks.filesystemGrants.mockResolvedValueOnce(initial).mockResolvedValueOnce({ ...initial, node_shares_enabled: false });
  mocks.replaceFilesystemGrants.mockResolvedValueOnce(saved).mockRejectedValueOnce(new HttpError(409, 'Conflict', null));
  render('?recipient_test=' + first, 'configured', 'filesystem');
  await vi.waitFor(() => expect(control<HTMLInputElement>(sharesGate).checked).toBe(true));
  click(readAccess);
  click(save);
  await vi.waitFor(() => expect(document.querySelector(sharesGate)).toBeNull());
  expect(document.body.textContent).not.toContain('Allow file and folder shares');
  click('fieldset[aria-label="Direct access to Reports"] input[value="none"]');
  click(save);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Filesystem access or memberships changed'));
  expect(mocks.replaceFilesystemGrants).toHaveBeenLastCalledWith(recipient, {
    expected_etag: saved.etag, enabled: true, node_shares_enabled: true, direct: []
  });
  flushSync(() => button('Discard and reload').click());
  await vi.waitFor(() => expect(control<HTMLInputElement>(sharesGate).checked).toBe(false));
});

it('edits ungated recipient grants, discards and reopens direct access without losing inheritance', async (): Promise<void> => {
  const layout = await layoutLoad({ fetch: vi.fn(), parent: vi.fn() });
  generations.set('current', layout.permissionPickers);
  const recipient = { kind: 'recipient_test', target_id: first };
  const query = '?recipient_test=' + first;
  const url = new URL('connectors' + query, root);
  await expect(loadPage({ url, fetch: vi.fn(), parent: vi.fn().mockResolvedValue(layout) })).rejects.toMatchObject({
    status: 307, location: '/admin/access/permissions/skills' + query
  });
  mocks.recipients.mockResolvedValue([{ id: first, label: 'Archive', description: '', issue: null }]);
  mocks.labels.mockResolvedValue(({ group_id }) => group_id);
  const policy = { target: recipient, enabled: true, requires_opt_in: false };
  const row = { ...namespace, effective: 'read_write' as const };
  const initial = { ...files, ...policy, namespaces: [row] };
  const saved = { ...initial, node_shares_enabled: true, etag: 'b'.repeat(64), namespaces: [{ ...row, direct: 'read' as const }] };
  mocks.filesystemGrants.mockResolvedValueOnce(initial).mockResolvedValueOnce(saved);
  mocks.replaceFilesystemGrants.mockResolvedValueOnce(saved);
  mocks.skillGrants.mockResolvedValueOnce({ ...snapshot, ...policy, effective: [reference] });
  render(query, 'configured', 'filesystem');
  await vi.waitFor(() => expect(control<HTMLInputElement>(readAccess).checked).toBe(false));
  expect([...document.querySelectorAll('nav a')].map((link) => link.textContent)).toEqual(['Skills', 'Filesystem']);
  expect(document.body.textContent).not.toContain('Enable Filesystem');
  expect(document.body.textContent).toContain('Namespace write access includes file deletion');
  expect(document.body.textContent).not.toContain('Previous opt-ins');
  expect(document.body.textContent).toContain('op: Read · eng: Read and write');
  click(readAccess);
  flushSync(() => button('Discard').click());
  expect(control<HTMLInputElement>(readAccess).checked).toBe(false);
  click(readAccess);
  click(sharesGate);
  click(save);
  await vi.waitFor(() => expect(document.querySelector('[aria-label="All changes saved"]')).not.toBeNull());
  expect(mocks.replaceFilesystemGrants).toHaveBeenCalledExactlyOnceWith(recipient, {
    expected_etag: files.etag, enabled: true, node_shares_enabled: true, direct: [{ namespace_id: namespace.namespace_id, access: 'read' }]
  });
  expect(navigate('skills' + query)).toBe(true);
  await vi.waitFor(() => expect(control(expand)).toBeTruthy());
  click(expand);
  expect(document.body.textContent).not.toContain('Enable Skills');
  expect(document.body.textContent).toContain('Effective · Direct · Inherited from op, eng');
  expect(mocks.skillGrants).toHaveBeenCalledExactlyOnceWith(recipient);
  expect(navigate('filesystem' + query)).toBe(true);
  await vi.waitFor(() => expect(control<HTMLInputElement>(readAccess).checked).toBe(true));
  expect(document.body.textContent).toContain('Effective: Read and write');
  expect(document.querySelector(filesystemGate)).toBeNull();
  expect(control<HTMLInputElement>(sharesGate).checked).toBe(true);
  expect(mocks.filesystemGrants.mock.calls).toEqual([[recipient], [recipient]]);
  expect(mocks.catalogue).toHaveBeenCalledOnce();
  expect(mocks.list).not.toHaveBeenCalled();
  expect(mocks.connectorGrants).not.toHaveBeenCalled();
});

it('switches through the registered Skills-only directory and guards the draft across kinds', async (): Promise<void> => {
  const confirm = vi.fn<() => boolean>().mockReturnValue(false);
  vi.stubGlobal('confirm', confirm);
  mocks.services.mockResolvedValue([{ id: second, label: 'Scheduler', description: '', issue: null }]);
  mocks.labels.mockResolvedValue(() => 'Service owners');
  const late = Promise.withResolvers<Awaited<ReturnType<AgentTokens['list']>>>();
  mocks.list.mockReturnValueOnce(late.promise);
  render('?agents', 'configured', 'connectors');
  const services = control<HTMLAnchorElement>('aside a[href$="?services"]');
  expect(services.pathname).toBe('/admin/access/permissions/skills');
  expect(navigate(services.href, 'goto')).toBe(true);
  await vi.waitFor(() => expect(document.querySelector(gate)).not.toBeNull());
  late.resolve([]);
  await late.promise;
  await tick();
  expect(control('.group-header h3').textContent).toBe('Scheduler');
  expect(control('aside a[aria-current=true]').textContent).toBe('Services');
  expect(document.querySelectorAll('nav a')).toHaveLength(1);
  expect(control('nav a').getAttribute('href')).toBe('/admin/access/permissions/skills?service_test=' + second);
  expect(mocks.services).toHaveBeenCalledOnce();
  expect(mocks.labels).toHaveBeenCalledOnce();
  expect(mocks.list).toHaveBeenCalledOnce();
  expect(mocks.listGroups).not.toHaveBeenCalled();
  expect(mocks.connectorGrants).not.toHaveBeenCalled();
  expect(mocks.skillGrants).toHaveBeenCalledExactlyOnceWith({ kind: 'service_test', target_id: second });
  click(expand);
  expect(document.body.textContent).toContain('Inherited from Service owners');
  click(gate);
  const agents = control<HTMLAnchorElement>('aside a[href$="?agents"]');
  expect(agents.pathname).toBe('/admin/access/permissions/skills');
  expect(navigate(agents.href, 'goto')).toBe(false);
  confirm.mockReturnValue(true);
  expect(navigate(agents.href, 'goto')).toBe(true);
  await vi.waitFor(() => expect(control('.group-header h3').textContent).toBe('Writer'));
  expect(mocks.skillGrants).toHaveBeenLastCalledWith(target);
});

it.each([
  ['?agents', 'Manage agents', '/admin/access/agent-tokens'],
  ['?services', 'Manage services', '/admin/access']
])('links an empty %s directory to its own management page', async (query, label, href): Promise<void> => {
  mocks.services.mockResolvedValue([]);
  mocks.list.mockResolvedValue([]);
  render(query);
  await vi.waitFor(() => expect(control('p a').textContent).toBe(label));
  expect(control('p a').getAttribute('href')).toBe(href);
  expect(mocks.skillGrants).not.toHaveBeenCalled();
});

it.each([['malformed', 'invalid'], ['duplicate', first]])('rejects a %s directory before requesting any detail', async (_, id): Promise<void> => {
  const entry = { id: first, label: 'Archive', description: '', issue: null };
  mocks.recipients.mockResolvedValue([entry, { ...entry, id }]);
  render('?recipients');
  await vi.waitFor(() => expect(control('[role=alert]').textContent).toContain('unavailable'));
  expect(mocks.labels).not.toHaveBeenCalled();
  expect(mocks.skillGrants).not.toHaveBeenCalled();
  expect(document.querySelector('.group-header')).toBeNull();
});

it('retires old authority when a new catalogue generation removes the picker', async (): Promise<void> => {
  const late = Promise.withResolvers<TargetSkillGrantView>();
  mocks.skillGrants.mockReturnValueOnce(late.promise);
  render();
  await vi.waitFor(() => expect(mocks.skillGrants).toHaveBeenCalledOnce());
  mocks.catalogue.mockResolvedValueOnce({ targets: catalogue.targets.filter(({ kind }) => kind !== 'agent') });
  const result = await layoutLoad({ fetch: vi.fn(), parent: vi.fn() });
  generations.set('current', result.permissionPickers);
  await tick();
  expect(control('[role=alert]').textContent).toContain('unavailable');
  late.resolve(snapshot);
  await late.promise;
  await tick();
  expect(document.querySelector('input, form, .group-header')).toBeNull();
  expect(mocks.groupSkills).not.toHaveBeenCalled();
  expect(mocks.list).toHaveBeenCalledOnce();
});

it.each(['skills', 'filesystem', 'tool-exposure'])('rejects %s snapshot policy that contradicts the catalogue', async (tab): Promise<void> => {
  const inconsistent = { requires_opt_in: false, enabled: true };
  mocks.skillGrants.mockResolvedValueOnce({ ...snapshot, ...inconsistent });
  mocks.toolExposure.mockResolvedValueOnce({ ...exposure, ...inconsistent });
  mocks.filesystemGrants.mockResolvedValueOnce({ ...files, ...inconsistent });
  render('?agent=' + first, 'configured', tab);
  await vi.waitFor(() => expect(control('[role=alert]')).toBeTruthy());
  expect(document.querySelector('input, form, [role=combobox]')).toBeNull();
});

it.each(['?unregistered=' + first, '?service_test=', '?services=x', '?services&services', '?services&agent=' + first,
  '?group=team&service_test=' + first, '?service_test=' + first + '&service_test=' + first,
  '?services&service_test=' + first])('refuses ambiguous or malformed picker selection %s', (query): void => {
  render(query);
  expect(control('[role=alert]').textContent).toContain('unavailable');
  expect(mocks.services).not.toHaveBeenCalled();
  expect(mocks.list).not.toHaveBeenCalled();
  expect(mocks.groupSkills).not.toHaveBeenCalled();
  expect(mocks.skillGrants).not.toHaveBeenCalled();
});

it('stages provider choices without changing saved mixed routes, then enables and resets without disabling', async (): Promise<void> => {
  render('?agents', 'configured', 'tool-exposure');
  await vi.waitFor(() => expect(control<HTMLInputElement>(exposureGate).checked).toBe(false));
  expect(mocks.toolExposure).toHaveBeenCalledExactlyOnceWith(target);
  expect(mocks.skillGrants).not.toHaveBeenCalled();
  expect(mocks.connectorGrants).not.toHaveBeenCalled();
  expect(control('nav [aria-current=page]').getAttribute('href')).toBe('/admin/access/permissions/tool-exposure?agent=' + first);
  expect(document.body.textContent).not.toContain('Built-in tools');
  expect(document.body.textContent).toContain('Default: Code Mode');
  expect(control('summary').textContent).toContain('Saved effective mode: Varies by tool');
  click('summary');
  const evidence = control('details').textContent;
  expect(evidence).toContain('export · Deferred · Granting groups');
  expect(evidence).toContain('Direct grant');
  expect(evidence).toContain('Engineers · Code Mode (default)');
  expect(evidence).toContain('Operators · Deferred');
  expect(evidence).toContain(groups[0].instance_id);
  expect(evidence).toContain('read · Code Mode · Deployment default');
  expect(document.body.textContent).toContain('Unavailable · Reset only');
  expect(document.querySelector('[aria-label="Tool exposure for connector:missing"]')).toBeNull();
  expect(document.body.textContent).toContain('upload · Direct · Direct required');
  click('[aria-label="Tool exposure for Uploads"]');
  expect([...document.querySelectorAll('[role=option]')].map((item) => item.textContent?.trim())).toEqual(['Inherit', 'Direct']);
  click('[role=option][id$="-inherit"]');
  await tick();
  click('[aria-label="Inherit for connector:missing"]');
  click(reports);
  click('[role=option][id$="-deferred"]');
  await tick();
  expect(control('details').textContent).toBe(evidence);
  expect(control<HTMLInputElement>(exposureGate).checked).toBe(false);
  expect(document.body.textContent).toContain('Staged');
  const staged: TargetExposureView = {
    ...exposure, etag: 'b'.repeat(64), providers: exposure.providers.slice(1),
    overrides: [{ provider_key: 'connector:reports', mode: 'deferred' }]
  };
  mocks.replaceToolExposure.mockResolvedValueOnce(staged);
  button('Save changes').click();
  await vi.waitFor(() => expect(document.body.textContent).not.toContain('connector:missing'));
  expect(mocks.replaceToolExposure).toHaveBeenCalledExactlyOnceWith(target, {
    expected_etag: exposure.etag, enabled: false, overrides: staged.overrides
  });
  expect(control(reports).textContent).toContain('Deferred');
  click(exposureGate);
  const enabled: TargetExposureView = {
    ...staged, enabled: true, etag: 'c'.repeat(64),
    providers: [{ ...staged.providers[0], operations: staged.providers[0].operations.map((operation) => ({
      ...operation, mode: 'deferred', source: 'target'
    })) }, staged.providers[1]]
  };
  mocks.replaceToolExposure.mockResolvedValueOnce(enabled);
  button('Save changes').click();
  await vi.waitFor(() => expect(control('summary').textContent).toContain('Saved effective mode: Deferred'));
  expect(control('details').textContent).toContain('Target override');
  expect(mocks.replaceToolExposure).toHaveBeenLastCalledWith(target, {
    expected_etag: staged.etag, enabled: true, overrides: staged.overrides
  });
  flushSync(() => button('Inherit all').click());
  expect(control<HTMLInputElement>(exposureGate).checked).toBe(true);
  expect(control(reports).textContent).toContain('Inherit');
  flushSync(() => button('Discard').click());
  expect(control(reports).textContent).toContain('Deferred');
  click('[aria-label="Inherit for Reports"]');
  mocks.replaceToolExposure.mockResolvedValueOnce({ ...staged, enabled: true, overrides: [] });
  button('Save changes').click();
  await vi.waitFor(() => expect(control('summary').textContent).toContain('Varies by tool'));
  expect(mocks.replaceToolExposure).toHaveBeenLastCalledWith(target, { expected_etag: enabled.etag, enabled: true, overrides: [] });
});

it('retains failed exposure drafts through a failed reload, then respects refreshed read-only authority', async (): Promise<void> => {
  render('?agents', 'configured', 'tool-exposure');
  await vi.waitFor(() => expect(document.querySelector(reports)).not.toBeNull());
  click(exposureGate);
  mocks.replaceToolExposure.mockRejectedValueOnce(new HttpError(409, 'Conflict', null));
  button('Save changes').click();
  await vi.waitFor(() => expect(control('[role=alert]').textContent).toContain('Reload permissions'));
  expect(button('Save changes').disabled).toBe(true);
  expect(mocks.replaceToolExposure).toHaveBeenCalledExactlyOnceWith(target, {
    expected_etag: exposure.etag, enabled: true, overrides: exposure.overrides
  });
  expect(control<HTMLInputElement>(exposureGate).checked).toBe(true);
  expect(mocks.toolExposure).toHaveBeenCalledOnce();
  mocks.toolExposure.mockRejectedValueOnce(new Error('Unavailable'));
  click('[role=alert] button');
  await vi.waitFor(() => expect(control('[role=alert]').textContent).toContain('Could not load'));
  expect(control<HTMLInputElement>(exposureGate).checked).toBe(true);
  mocks.toolExposure.mockResolvedValueOnce({ ...exposure, can_edit: false });
  click('[role=alert] button');
  await vi.waitFor(() => expect(document.querySelector(exposureGate)).toBeNull());
  expect(document.querySelector(reports)).toBeNull();
  expect(document.body.textContent).not.toContain('Save changes');
  expect(document.body.textContent).toContain('Tool exposure is read-only');
  expect(document.body.textContent).toContain('Disabled');
  expect(control('summary').textContent).toContain('Varies by tool');
});

it('guards exposure history and pending writes, fencing stale reads and saves when targets and accounts change', async (): Promise<void> => {
  const pending = Promise.withResolvers<TargetExposureView>();
  const saving = Promise.withResolvers<TargetExposureView>();
  mocks.toolExposure.mockReturnValueOnce(pending.promise);
  mocks.replaceToolExposure.mockReturnValueOnce(saving.promise);
  const confirm = vi.fn<() => boolean>().mockReturnValue(false);
  vi.stubGlobal('confirm', confirm);
  render('?agents', 'configured', 'tool-exposure');
  await vi.waitFor(() => expect(mocks.toolExposure).toHaveBeenCalledOnce());
  expect(navigate('tool-exposure?agent=' + second)).toBe(true);
  await vi.waitFor(() => expect(control<HTMLInputElement>(exposureGate).checked).toBe(false));
  pending.resolve({ ...exposure, enabled: true });
  await pending.promise;
  await tick();
  expect(control('.group-header h3').textContent).toBe('Reader');
  expect(control<HTMLInputElement>(exposureGate).checked).toBe(false);
  click(exposureGate);
  expect(navigate('skills?agent=' + second)).toBe(false);
  expect(navigate('tool-exposure?agents')).toBe(false);
  expect(confirm).toHaveBeenCalledTimes(2);
  flushSync(() => button('Save changes').click());
  expect(navigate('tool-exposure?agent=' + first)).toBe(false);
  expect(control<HTMLButtonElement>('aside li button').disabled).toBe(true);
  expect(confirm).toHaveBeenCalledTimes(2);
  flushSync(() => inputs.set('account', 'replacement'));
  await vi.waitFor(() => expect(control<HTMLInputElement>(exposureGate).checked).toBe(false));
  saving.resolve({ ...exposure, target: { ...target, target_id: second }, enabled: true });
  await saving.promise;
  await tick();
  expect(control<HTMLInputElement>(exposureGate).checked).toBe(false);
  click(exposureGate);
  confirm.mockReturnValue(true);
  click('aside li button');
  await vi.waitFor(() => expect(control('.group-header h3').textContent).toBe('Writer'));
  expect(mocks.toolExposure).toHaveBeenLastCalledWith(target);
  expect(navigate('skills?agent=' + first)).toBe(true);
  await vi.waitFor(() => expect(document.querySelector(gate)).not.toBeNull());
});

it('stages exact direct grants while disabled and previews every inherited source without granting it directly', async (): Promise<void> => {
  render('?agents');
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).checked).toBe(false));
  expect(mocks.skillGrants).toHaveBeenCalledExactlyOnceWith(target);
  expect(mocks.connectorGrants).not.toHaveBeenCalled();
  expect(mocks.groupSkills).not.toHaveBeenCalled();
  expect(control('nav a').getAttribute('href')).toBe('/admin/access/permissions/connectors?agent=' + first);
  expect(document.body.textContent).toContain('current and future group memberships');
  click(expand);
  expect(document.body.textContent).toContain('Disabled · Direct · Inherited from Operators, Engineers');
  click(direct);
  expect(document.body.textContent).toContain('Disabled · Inherited from Operators, Engineers');
  click(gate);
  expect(document.body.textContent).toContain('Effective · Inherited from Operators, Engineers');
  click('button[aria-label="Skills for Two"]');
  expect(document.body.textContent).toContain('No access');
  click('input[aria-label="Direct grant for review from Two"]');
  expect(document.body.textContent).toContain('Effective · Direct');
  click(gate);
  expect(mocks.replaceSkillGrants).not.toHaveBeenCalled();
  mocks.replaceSkillGrants.mockResolvedValue({ ...snapshot, etag: 'b'.repeat(64), direct: [other] });
  click(save);
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).disabled).toBe(false));
  expect(mocks.replaceSkillGrants).toHaveBeenCalledExactlyOnceWith(target, { expected_etag: snapshot.etag, enabled: false, direct: [other] });
  expect(document.body.textContent).toContain('Disabled · Direct');
  click(gate);
  mocks.replaceSkillGrants.mockResolvedValue({ ...snapshot, enabled: true, direct: [other], effective: [reference, other] });
  click(save);
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).disabled).toBe(false));
  expect(mocks.replaceSkillGrants).toHaveBeenLastCalledWith(target, { expected_etag: 'b'.repeat(64), enabled: true, direct: [other] });
  expect(control<HTMLButtonElement>(save).disabled).toBe(true);
});

it('preserves unlisted direct grants on gate-only and item changes without copying inherited skills', async (): Promise<void> => {
  const unlisted = { ...reference, source_id: 'ba309d54-9f75-4357-b38b-25530cf29692' };
  const initial = { ...snapshot, direct: [unlisted] };
  const enabled = { ...initial, enabled: true, etag: 'b'.repeat(64) };
  mocks.skillGrants.mockResolvedValue(initial);
  mocks.replaceSkillGrants.mockResolvedValueOnce(enabled).mockResolvedValueOnce({ ...enabled, direct: [unlisted, other] });
  render();
  await vi.waitFor(() => expect(document.querySelector(gate)).not.toBeNull());
  click(gate);
  click(save);
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).disabled).toBe(false));
  expect(mocks.replaceSkillGrants).toHaveBeenCalledExactlyOnceWith(target, {
    expected_etag: initial.etag, enabled: true, direct: [unlisted]
  });
  click('button[aria-label="Skills for Two"]');
  click('input[aria-label="Direct grant for review from Two"]');
  click(save);
  await vi.waitFor(() => expect(mocks.replaceSkillGrants).toHaveBeenLastCalledWith(target, {
    expected_etag: enabled.etag, enabled: true, direct: [unlisted, other]
  }));
});

it('retains the conflicting draft and refuses another save until a fresh reload', async (): Promise<void> => {
  render();
  await vi.waitFor(() => expect(document.querySelector(gate)).not.toBeNull());
  click(expand);
  click(gate);
  click(direct);
  mocks.replaceSkillGrants.mockRejectedValueOnce(new HttpError(409, 'Conflict', null));
  click(save);
  await vi.waitFor(() => expect(document.body.textContent).toContain('Reload permissions'));
  expect(control<HTMLInputElement>(gate).checked).toBe(true);
  expect(control<HTMLInputElement>(direct).checked).toBe(false);
  expect(control<HTMLInputElement>(direct).disabled).toBe(true);
  expect(control<HTMLButtonElement>(save).disabled).toBe(true);
  click(save);
  expect(mocks.replaceSkillGrants).toHaveBeenCalledTimes(1);
  click('[role=alert] button');
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).checked).toBe(false));
  expect(mocks.skillGrants).toHaveBeenCalledTimes(2);
  click(expand);
  expect(control<HTMLInputElement>(direct).checked).toBe(true);
});

it('guards identity, category and history, blocks pending navigation and fences late saves after account replacement', async (): Promise<void> => {
  const pending = Promise.withResolvers<TargetSkillGrantView>();
  mocks.replaceSkillGrants.mockReturnValueOnce(pending.promise);
  const confirm = vi.fn<() => boolean>().mockReturnValue(false);
  vi.stubGlobal('confirm', confirm);
  render();
  await vi.waitFor(() => expect(document.querySelector(gate)).not.toBeNull());
  click(gate);
  click('aside li:nth-child(2) button');
  expect(mocks.goto).toHaveBeenCalledWith('/admin/access/permissions/skills?agent=' + second, expect.anything());
  expect(navigate('connectors?agent=' + first)).toBe(false);
  expect(navigate('skills?group=team')).toBe(false);
  expect(confirm).toHaveBeenCalledTimes(3);
  expect(control<HTMLInputElement>(gate).checked).toBe(true);
  click(save);
  expect(navigate('skills?agent=' + second)).toBe(false);
  expect(control<HTMLButtonElement>('aside li:nth-child(2) button').disabled).toBe(true);
  expect(confirm).toHaveBeenCalledTimes(3);
  flushSync(() => inputs.set('account', 'replacement'));
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).checked).toBe(false));
  pending.resolve({ ...snapshot, enabled: true, effective: [reference] });
  await pending.promise;
  await tick();
  expect(control<HTMLInputElement>(gate).checked).toBe(false);
  expect(mocks.skillGrants).toHaveBeenCalledTimes(2);
  click(gate);
  confirm.mockReturnValue(true);
  click('aside li:nth-child(2) button');
  await vi.waitFor(() => expect(control('.group-header h3').textContent).toBe('Reader'));
  expect(mocks.skillGrants).toHaveBeenLastCalledWith({ kind: 'agent', target_id: second });
  expect(navigate('connectors?agent=' + second)).toBe(true);
  await vi.waitFor(() => expect(mocks.connectorGrants).toHaveBeenCalledExactlyOnceWith({ kind: 'agent', target_id: second }));
  expect(document.querySelector(gate)).toBeNull();
  expect(navigate('skills?agent=' + first)).toBe(true);
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).checked).toBe(false));
  expect(control('.group-header h3').textContent).toBe('Writer');
});

it('discards a gate-only draft even with an empty catalogue', async (): Promise<void> => {
  mocks.skillGrants.mockResolvedValue({ ...snapshot, items: [], direct: [], inherited: [] });
  render();
  await vi.waitFor(() => expect(document.body.textContent).toContain('No published skills.'));
  click(gate);
  expect(control<HTMLButtonElement>(save).disabled).toBe(false);
  click('form button[type=button]');
  expect(control<HTMLInputElement>(gate).checked).toBe(false);
  expect(control<HTMLButtonElement>(save).disabled).toBe(true);
  expect(mocks.replaceSkillGrants).not.toHaveBeenCalled();
});

it('allows server-authorized edits with local workspace presentation', async (): Promise<void> => {
  mocks.groupSkills.mockResolvedValue({ group_id: 'team', target: { kind: 'group', target_id: 'instance-team' }, can_edit: true, items: [{ ...snapshot.items[0], granted: true }] });
  render('?agent=' + first, 'local');
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).disabled).toBe(false));
  click(expand);
  click(direct);
  click(gate);
  click('form button[type=button]');
  expect(control<HTMLInputElement>(direct).checked).toBe(true);
  expect(control<HTMLInputElement>(gate).checked).toBe(false);
  expect(navigate('skills?group=team')).toBe(true);
  await vi.waitFor(() => expect(document.querySelector(gate)).toBeNull());
  await vi.waitFor(() => expect(document.querySelector(expand)).not.toBeNull());
  click(expand);
  expect(control<HTMLInputElement>('input[aria-label="Stored grant for review from One"]').disabled).toBe(false);
});

it('ignores a late Skills read across history changes and refuses mixed identities', async (): Promise<void> => {
  const pending = Promise.withResolvers<TargetSkillGrantView>();
  mocks.skillGrants.mockReturnValueOnce(pending.promise);
  render();
  await vi.waitFor(() => expect(mocks.skillGrants).toHaveBeenCalledOnce());
  expect(navigate('skills?agent=' + second)).toBe(true);
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).checked).toBe(false));
  pending.resolve({ ...snapshot, enabled: true });
  await pending.promise;
  await tick();
  expect(control('.group-header h3').textContent).toBe('Reader');
  expect(control<HTMLInputElement>(gate).checked).toBe(false);
  expect(navigate('skills?agent=' + first + '&group=team')).toBe(true);
  await tick();
  expect(document.querySelector(gate)).toBeNull();
  expect(document.body.textContent).toContain('unavailable');
  expect(mocks.skillGrants).toHaveBeenCalledTimes(2);
  expect(mocks.groupSkills).not.toHaveBeenCalled();
});

it('removes Skills editing when a successful replacement withdraws server eligibility', async (): Promise<void> => {
  mocks.replaceSkillGrants.mockResolvedValueOnce({ ...snapshot, can_edit: false, enabled: true });
  render('?agent=' + first, 'local');
  await vi.waitFor(() => expect(control<HTMLInputElement>(gate).disabled).toBe(false));
  click(gate);
  click(save);
  await vi.waitFor(() => expect(document.body.textContent).toContain('read-only'));
  click(expand);
  expect(document.querySelector('input, form')).toBeNull();
  expect(mocks.replaceSkillGrants).toHaveBeenCalledOnce();
});

it.each(['configured', 'local'] as const)('hides Skills edits when denied by the server with %s presentation', async (mode): Promise<void> => {
  mocks.skillGrants.mockResolvedValue({ ...snapshot, can_edit: false });
  mocks.groupSkills.mockResolvedValue({ group_id: 'team', target: { kind: 'group', target_id: 'instance-team' }, can_edit: false, items: [{ ...snapshot.items[0], granted: true }] });
  render('?agent=' + first, mode);
  await vi.waitFor(() => expect(document.body.textContent).toContain('read-only'));
  click(expand);
  expect(document.querySelector('input, form')).toBeNull();
  expect(document.body.textContent).toContain('1 / 1 direct grants');
  expect(document.body.textContent).toContain('Direct grant');
  click('button[aria-label="Skills for Two"]');
  expect(document.body.textContent).toContain('0 / 1 direct grants');
  expect(document.body.textContent).toContain('No direct grant');
  expect(mocks.replaceSkillGrants).not.toHaveBeenCalled();
  expect(navigate('skills?group=team')).toBe(true);
  await vi.waitFor(() => expect(mocks.groupSkills).toHaveBeenCalledOnce());
  await vi.waitFor(() => expect(document.body.textContent).toContain('read-only'));
  click(expand);
  expect(document.body.textContent).toContain('1 / 1 stored grants');
  expect(document.body.textContent).toContain('Stored grant');
  expect(document.querySelector('input, form')).toBeNull();
});
