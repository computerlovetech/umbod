import { afterEach, vi, type Mock, type MockInstance } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { SvelteMap } from 'svelte/reactivity';
import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
import type { GroupTargetGrants } from '#lib/admin/permission-targets.js';
import type { GroupPermissionsTab } from '#lib/workspace/access-navigation.js';
import { BrowserGroupPermissionsLoader } from './group-permissions-loader';
import { connectorDefaults } from './group-editor.test-support';
import WorkspaceTestHarness from './WorkspaceTestHarness.test-support.svelte';

type Navigation = {
  to: { url: URL; route: { id: string } };
  type: 'popstate' | 'goto';
  willUnload: boolean;
  shallow: boolean;
  cancel(): void;
};

const mocks = vi.hoisted(() => ({
  beforeNavigate: vi.fn<(handler: (event: Navigation) => void) => void>(),
  goto: vi.fn<(path: string) => Promise<void>>(),
  current: vi.fn<() => URL>(),
  groups: vi.fn<() => CatalogueGroup[]>(),
  adminApi: vi.fn<() => object>()
}));

vi.mock('$app/navigation', () => ({ beforeNavigate: mocks.beforeNavigate, goto: mocks.goto }));
vi.mock('$app/state', () => ({
  navigating: { to: null, from: null },
  page: { get data(): { permissionGroups: CatalogueGroup[] } { return { permissionGroups: mocks.groups() }; }, get url(): URL { return mocks.current(); }, state: {} }
}));
vi.mock('#lib/admin/infrastructure/admin-api.js', () => ({ adminApi: mocks.adminApi }));

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
  document.body.replaceChildren();
});

interface WorkspaceFixture {
  detail: MockInstance<BrowserGroupPermissionsLoader['loadGroup']>;
  targets: MockInstance<BrowserGroupPermissionsLoader['loadConnectorInventory']>;
  assignable: MockInstance<BrowserGroupPermissionsLoader['loadAssignableTargets']>;
  save: Mock<GroupTargetGrants['patchGroupConnectors']>;
  listSkills: Mock<GroupTargetGrants['groupSkills']>;
  namespaces: Mock<GroupTargetGrants['groupFilesystem']>;
  patchNamespace: Mock<GroupTargetGrants['patchGroupFilesystem']>;
  exposure: Mock<GroupTargetGrants['groupExposure']>;
  write: Mock<GroupTargetGrants['patchGroupExposure']>;
  confirm: Mock<() => boolean>;
  navigate: (path: string, type?: Navigation['type']) => boolean;
  render: (tab: GroupPermissionsTab, query?: string) => void;
  account: (id: string) => void;
  catalogue: (groups: CatalogueGroup[]) => void;
}

export function createWorkspace(): WorkspaceFixture {
  const root = 'https://umbod.test/admin/access/permissions/';
  const inputs = new SvelteMap([['account', 'original']]);
  const groups = new SvelteMap<string, CatalogueGroup[]>([['groups', [
    { group_id: 'a', instance_id: 'instance-a', label: 'Operators', description: '', revision: 1 },
    { group_id: 'b', instance_id: 'instance-b', label: 'Readers', description: '', revision: 1 }
  ]]]);
  const namespaces = vi.fn<GroupTargetGrants['groupFilesystem']>((recipient) => Promise.resolve({ ...recipient, can_edit: true, namespaces: [], nodes: [] }));
  const patchNamespace = vi.fn<GroupTargetGrants['patchGroupFilesystem']>().mockResolvedValue(undefined);
  const listSkills = vi.fn<GroupTargetGrants['groupSkills']>((recipient) => Promise.resolve({ ...recipient, items: [], can_edit: true }));
  const exposure = vi.fn<GroupTargetGrants['groupExposure']>((recipient) => Promise.resolve({ ...recipient, providers: [], overrides: [] }));
  const write = vi.fn<GroupTargetGrants['patchGroupExposure']>().mockResolvedValue(undefined);
  const save = vi.fn<GroupTargetGrants['patchGroupConnectors']>().mockResolvedValue(undefined);
  mocks.adminApi.mockReturnValue({
    permissionTargets: {
      groupSkills: listSkills, groupFilesystem: namespaces, patchGroupFilesystem: patchNamespace,
      groupExposure: exposure, patchGroupExposure: write, patchGroupConnectors: save
    }, skillSources: { list: () => Promise.resolve([]) }
  });
  const detail = vi.spyOn(BrowserGroupPermissionsLoader.prototype, 'loadGroup').mockImplementation(({ group_id, target }) => Promise.resolve({
    groupId: group_id, groupInstance: target.target_id, connectorIds: [], capabilities: []
  }));
  const assignable = vi.spyOn(BrowserGroupPermissionsLoader.prototype, 'loadAssignableTargets').mockResolvedValue([]);
  const targets = vi.spyOn(BrowserGroupPermissionsLoader.prototype, 'loadConnectorInventory').mockResolvedValue({
    targets: [{ ...connectorDefaults, id: 'reports', displayName: 'Reports', capabilities: [] }], summaries: []
  });

  const confirm = vi.fn<() => boolean>().mockReturnValue(false);
  vi.stubGlobal('confirm', confirm);
  mocks.groups.mockImplementation(() => groups.get('groups')!);
  mocks.current.mockImplementation(() => new URL(inputs.get('location')!));

  function navigate(path: string, type: Navigation['type'] = 'popstate'): boolean {
    const url = new URL(path, root);
    const cancel = vi.fn();
    mocks.beforeNavigate.mock.calls[0][0]({ type, to: { url, route: { id: url.pathname } }, willUnload: false, shallow: false, cancel });
    if (cancel.mock.calls.length) return false;
    inputs.set('location', url.href);
    return true;
  }

  mocks.goto.mockImplementation((path): Promise<void> => { navigate(path, 'goto'); return Promise.resolve(); });

  return {
    detail, targets, assignable, save, listSkills, namespaces, patchNamespace, exposure, write, confirm, navigate,
    account(id): void { inputs.set('account', id); },
    catalogue(entries): void { groups.set('groups', entries); },
    render(tab, query = '?group=a'): void {
      inputs.set('location', root + tab + query);
      component = mount(WorkspaceTestHarness, { target: document.body, props: {
        get account(): string { return inputs.get('account')!; }
      } });
      flushSync();
    }
  };
}
