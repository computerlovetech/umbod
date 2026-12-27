import { afterEach, expect, test, vi } from 'vitest';
import { mount, tick, unmount } from 'svelte';
import { operationState } from '#lib/admin/operations/operation-state.svelte.js';
import { workspaceApi } from '#lib/workspace/infrastructure/workspace-api.js';
import { deferred } from '#lib/dashboard/usage-fixtures.test-support.js';
import type { WorkspaceProfile } from '#lib/workspace/domain/profile.js';
import { WorkspaceRoute } from './workspace-route.test-support.svelte';
import WorkspaceRootHarness from './WorkspaceRootHarness.test-support.svelte';

const navigation = vi.hoisted(() => ({
  route: undefined as WorkspaceRoute | undefined,
  after: undefined as ((event: { shallow: boolean }) => void) | undefined
}));

vi.mock('$app/state', () => ({
  page: {
    get url(): URL { return new URL(navigation.route?.pathname ?? '/dashboard', 'https://umbod.test'); },
    error: null, status: 200, route: { id: '/(workspace)/dashboard' }
  },
  navigating: { to: null, from: null }
}));
vi.mock('$app/navigation', () => ({
  beforeNavigate: vi.fn(),
  onNavigate: vi.fn(),
  afterNavigate: (callback: (event: { shallow: boolean }) => void): void => { navigation.after = callback; }
}));
vi.mock('#lib/workspace/infrastructure/workspace-api.js', () => ({ workspaceApi: vi.fn() }));
vi.mock('#lib/identity-directory/api.js', () => ({
  identityDirectoryApi: () => ({ observations: { observe: async (): Promise<void> => {} } })
}));

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  navigation.route = undefined;
  navigation.after = undefined;
  operationState.replace(null);
  document.body.replaceChildren();
  vi.restoreAllMocks();
});

const profile: WorkspaceProfile = {
  identity_key: 'account-one',
  user: { id: 'member', name: 'Member', email: 'member@example.test', picture: null },
  capabilities: { administration: false }
};

test('root retains sidebar and account DOM across child routes and reloads only after leaving the workspace group', async (): Promise<void> => {
  const get = vi.fn<() => Promise<WorkspaceProfile>>().mockResolvedValue(profile);
  vi.mocked(workspaceApi).mockReturnValue({ profile: { get } });
  const route = new WorkspaceRoute();
  navigation.route = route;
  component = mount(WorkspaceRootHarness, { target: document.body, props: { route } });
  await vi.waitFor(() => expect(document.querySelector('.account-name')?.textContent).toBe('Member'));
  const sidebar = document.querySelector('[aria-label="Workspace sidebar"]');
  const account = sidebar?.querySelector<HTMLButtonElement>('button[aria-haspopup="menu"]');
  expect(sidebar).not.toBeNull();
  expect(account).toBeDefined();
  expect(account).not.toBeNull();
  account!.click();
  await tick();
  expect(document.querySelector('[role="menu"] a[href="/settings"]')?.textContent?.trim()).toBe('Account settings');
  expect(document.querySelector('[role="menu"] a[href="/settings/tokens"]')?.textContent?.trim()).toBe('Access tokens');
  document.body.click();
  await tick();
  let heading = document.querySelector('h1');

  for (const path of ['/connectors', '/files', '/getting-started', '/settings', '/settings/tokens', '/dashboard']) {
    route.navigate(path);
    await tick();
    navigation.after!({ shallow: false });
    expect(document.querySelector('h1')?.textContent).toBe(path);
    expect(document.querySelector('h1')).not.toBe(heading);
    heading = document.querySelector('h1');
    expect(document.querySelector('[aria-label="Workspace sidebar"]')).toBe(sidebar);
    expect(sidebar?.querySelector('button[aria-haspopup="menu"]')).toBe(account);
    const currentLink = document.querySelector('nav a[aria-current="page"]');
    if (path.startsWith('/settings')) {
      expect(currentLink).toBeNull();
    } else {
      expect(currentLink?.getAttribute('href')).toBe(path);
    }
    expect(get).toHaveBeenCalledTimes(1);
  }

  route.navigate('/outside');
  await tick();
  expect(document.querySelector('[aria-label="Workspace sidebar"]')).toBeNull();
  route.navigate('/files');
  await tick();
  await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(2));
  expect(document.querySelector('[aria-label="Workspace sidebar"]')).not.toBe(sidebar);
});

test('Local mode shows a workspace control instead of the owner while preserving administration access', async (): Promise<void> => {
  const get = vi.fn<() => Promise<WorkspaceProfile>>().mockResolvedValue({
    ...profile,
    user: { ...profile.user, name: 'Local owner', email: 'local@umbod.invalid' },
    capabilities: { administration: true }
  });
  vi.mocked(workspaceApi).mockReturnValue({ profile: { get } });
  const route = new WorkspaceRoute();
  navigation.route = route;
  component = mount(WorkspaceRootHarness, { target: document.body, props: { route, mode: 'local' } });

  await vi.waitFor(() => expect(document.querySelector('nav a[href="/admin/connectors"]')).not.toBeNull());
  expect(get).toHaveBeenCalledOnce();
  const sidebar = document.querySelector('[aria-label="Workspace sidebar"]');
  expect(sidebar?.textContent).toContain('Local mode');
  expect(sidebar?.querySelector('a[aria-label="Access tokens"]')?.getAttribute('href')).toBe('/settings/tokens');
  expect(sidebar?.querySelector('button[aria-haspopup="menu"]')).toBeNull();
  expect(sidebar?.textContent).not.toMatch(/Local owner|local@umbod.invalid|Log out/);
});

test('the root supplies the same Local mode control to administration on desktop and mobile', async (): Promise<void> => {
  const route = new WorkspaceRoute();
  route.navigate('/admin/connectors');
  navigation.route = route;
  component = mount(WorkspaceRootHarness, { target: document.body, props: { route, mode: 'local', administration: true } });
  await tick();

  for (const selector of ['aside', '.mobile-workspace-bar']) {
    const region = document.querySelector(selector);
    expect(region?.textContent).toContain('Local mode');
    expect(region?.querySelector('a[aria-label="Access tokens"]')?.getAttribute('href')).toBe('/settings/tokens');
    expect(region?.querySelector('button[aria-haspopup="menu"]')).toBeNull();
    expect(region?.textContent).not.toMatch(/Local owner|local@umbod.invalid|Log out/);
  }
});

test('shallow connector selections retain operation feedback and workspace DOM until a full navigation', async (): Promise<void> => {
  vi.mocked(workspaceApi).mockReturnValue({ profile: { get: async (): Promise<WorkspaceProfile> => profile } });
  const route = new WorkspaceRoute();
  route.navigate('/admin/downstream-mcp-connectors?connector=first');
  navigation.route = route;
  component = mount(WorkspaceRootHarness, { target: document.body, props: { route } });
  await tick();
  navigation.after!({ shallow: false });
  const feedback = { status: 'saved', successMessage: 'Saved' };
  const owner = { route: '/admin/downstream-mcp-connectors', connectorId: 'first' };
  operationState.replace(feedback, owner);
  const sidebar = document.querySelector('[aria-label="Workspace sidebar"]');
  expect(sidebar).not.toBeNull();
  route.navigate('/admin/downstream-mcp-connectors?connector=second&capability=prompts');
  await tick();
  navigation.after!({ shallow: true });
  expect(operationState.forOwner(owner)).toEqual(feedback);
  expect(document.querySelector('[aria-label="Workspace sidebar"]')).toBe(sidebar);
  navigation.after!({ shallow: false });
  expect(operationState.forOwner(owner)).toBeNull();
});

test('leaving the group fences a late profile without caching it for reentry', async (): Promise<void> => {
  const pending = deferred<WorkspaceProfile>();
  const get = vi.fn<() => Promise<WorkspaceProfile>>().mockReturnValueOnce(pending.promise).mockResolvedValue({ ...profile, user: { ...profile.user, name: 'Replacement' } });
  vi.mocked(workspaceApi).mockReturnValue({ profile: { get } });
  const route = new WorkspaceRoute();
  navigation.route = route;
  component = mount(WorkspaceRootHarness, { target: document.body, props: { route } });
  await vi.waitFor(() => expect(get).toHaveBeenCalledTimes(1));
  route.navigate('/outside');
  await tick();
  pending.resolve(profile);
  await tick();
  expect(document.querySelector('[aria-label="Workspace sidebar"]')).toBeNull();
  route.navigate('/files');
  await tick();
  await vi.waitFor(() => expect(document.querySelector('.account-name')?.textContent).toBe('Replacement'));
  expect(get).toHaveBeenCalledTimes(2);
  expect(document.body.textContent).not.toContain('Member');
});
