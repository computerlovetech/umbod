import { afterEach, describe, expect, test, vi } from 'vitest';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import { mountWorkspace } from '#lib/components/workspace/mount-workspace.test-support.js';
import { tick, unmount } from 'svelte';
import type { HeaderAccountIdentityState } from '#lib/header/accountIdentity.js';
import type { WorkspaceProfile } from '#lib/workspace/domain/profile.js';
import { InMemoryDashboardApi } from '#lib/dashboard/infrastructure/in-memory-api.js';
import { catalogue, personalConnector, sharedConnector } from '#lib/dashboard/test-fixtures.js';
import { deferred } from '#lib/dashboard/usage-fixtures.test-support.js';
import { InMemoryPersonalConnectionsApi } from '#lib/personal-connections/infrastructure/in-memory-api.js';
import { authorizationHealth, selection } from '#lib/personal-connections/test-fixtures.js';
import { DashboardIdentityProps } from './identity-props.test-support.svelte';
import ConnectorsPage from './ConnectorsPage.svelte';

let component: ReturnType<typeof mountWorkspace> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  window.history.replaceState(null, '', '/');
  vi.restoreAllMocks();
});

function identity(id: string): HeaderAccountIdentityState {
  return { kind: 'visible', name: `Account ${id}`, email: null, picture: null, hiddenValues: { id: `header-${id}` } };
}

function profile(id: string): WorkspaceProfile {
  return { identity_key: `header-${id}`, user: { id: `header-${id}`, name: `Account ${id}`, email: null, picture: null }, capabilities: { administration: true } };
}

const catalogueA = {
  ...catalogue, personal_enabled: false,
  connectors: [{ ...catalogue.connectors[0], display_name: 'Account A connector', capabilities: [] }]
};
const catalogueB = {
  ...catalogueA, identity_key: 'account-two',
  connectors: [{ ...catalogueA.connectors[0], display_name: 'Account B connector' }]
};

test('personal filter and menu preserve the disconnect confirmation on navigation', async (): Promise<void> => {
  const personal = new InMemoryPersonalConnectionsApi([selection], { calendar: authorizationHealth });
  component = mountWorkspace(ConnectorsPage, { target: document.body, props: {
    createApi: () => new InMemoryDashboardApi(catalogue),
    createPersonalApi: () => personal,
    createWorkspaceApi: () => ({ profile: { get: () => Promise.resolve(profile('A')) } })
  } }, '/connectors');
  const trigger = 'button[aria-label="Personal access actions for Calendar"]';
  await afterPendingUpdates(() => expect(document.querySelector(trigger)).not.toBeNull());
  document.querySelector<HTMLInputElement>('input[value="personal"]')!.click();
  await tick();
  expect(document.body.textContent).not.toContain(sharedConnector.display_name);
  document.querySelector<HTMLButtonElement>(trigger)!.click();
  await tick();
  const disconnect = Array.from(document.querySelectorAll<HTMLButtonElement>('[role="menuitem"]'))
    .find((button) => button.textContent?.trim() === 'Disconnect');
  expect(disconnect).toBeDefined();
  disconnect!.click();
  await tick();
  expect(document.querySelector('#connector-name')?.textContent).toContain(personalConnector.display_name);
  expect(document.querySelector('[aria-label="Confirm disconnect"]')).not.toBeNull();
  document.querySelector<HTMLButtonElement>('#connector-tab-Permissions')!.click();
  await tick();
  expect(document.querySelector('[role="tabpanel"]')?.textContent).toContain('Your authorization is saved');
});

describe('Connectors identity source epochs', () => {
  test.each(['pending', 'loaded'] as const)('encoded recovery selection survives initial %s identity validation without starting OAuth', async (initialPhase): Promise<void> => {
    window.history.replaceState(null, '', '/connectors?connector=downstream_mcp%3Acalendar');
    const initialProfile = deferred<WorkspaceProfile>();
    const initialCatalogue = deferred<typeof catalogue>();
    const api = new InMemoryDashboardApi(catalogue);
    const personal = new InMemoryPersonalConnectionsApi([]);
    const start = vi.spyOn(personal.authorization, 'start');
    const list = vi.spyOn(api.catalogue, 'list').mockReturnValueOnce(initialCatalogue.promise).mockResolvedValue(catalogue);
    component = mountWorkspace(ConnectorsPage, { target: document.body, props: {
      createApi: () => api,
      createPersonalApi: () => personal,
      createWorkspaceApi: () => ({ profile: { get: () => initialProfile.promise } })
    } }, '/connectors');
    await afterPendingUpdates(() => expect(list).toHaveBeenCalledTimes(1));
    if (initialPhase === 'loaded') {
      initialCatalogue.resolve(catalogue);
      await afterPendingUpdates(() => expect(document.body.textContent).toContain(personalConnector.capability_description));
    }
    initialProfile.resolve(profile('A'));
    await afterPendingUpdates(() => expect(list).toHaveBeenCalledTimes(2));
    initialCatalogue.resolve(catalogue);
    await afterPendingUpdates(() => expect(document.body.textContent).toContain(personalConnector.capability_description));
    expect(document.querySelector('#connector-name')?.textContent).toContain(personalConnector.display_name);
    const click = async (label: string): Promise<void> => {
      const button = Array.from(document.querySelectorAll('button')).find((item) => item.textContent?.includes(label));
      expect(button).toBeDefined();
      button!.click();
      await tick();
    };
    await click('Your connectors');
    expect(start).not.toHaveBeenCalled();
    const search = document.querySelector<HTMLInputElement>('input[type="search"]')!;
    search.value = 'shared';
    search.dispatchEvent(new Event('input', { bubbles: true }));
    await tick();
    expect(document.body.textContent).not.toContain(personalConnector.display_name);
    await click(sharedConnector.display_name);
    expect(document.querySelector('#connector-name')?.textContent).toContain(sharedConnector.display_name);
    const overview = document.querySelector<HTMLButtonElement>('[role="tab"][aria-selected="true"]')!;
    overview.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
    await tick();
    const permissions = document.querySelector('[role="tab"][aria-selected="true"]');
    expect(permissions?.textContent).toBe('Permissions');
    expect(document.activeElement).toBe(permissions);
    expect(document.body.textContent).not.toContain('Full input schema');
    await click('Technical details');
    expect(document.querySelector('textarea[readonly][aria-label="Full input schema (read-only)"]')).not.toBeNull();
    await click('Technical details');
    window.dispatchEvent(new Event('focus'));
    await afterPendingUpdates(() => expect(list).toHaveBeenCalledTimes(3));
    expect(document.querySelector('[role="tabpanel"]')?.textContent).toContain('Read calendar events');
    await click('Your connectors');
    expect(document.activeElement?.textContent).toContain(sharedConnector.display_name);
    expect(document.querySelector<HTMLInputElement>('input[type="search"]')?.value).toBe('shared');
    expect(document.body.textContent).not.toContain('Read calendar events');
  });

  test.each([
    { destination: 'B', pending: false },
    { destination: 'hidden', pending: false },
    { destination: 'B', pending: true },
    { destination: 'hidden', pending: true }
  ] as const)('a parent $destination transition invalidates loaded profile A with pending=$pending data', async ({ destination, pending }): Promise<void> => {
    const inputs = new DashboardIdentityProps(identity('A'));
    const api = new InMemoryDashboardApi(catalogueA);
    const pendingCatalogueA = deferred<typeof catalogue>();
    const nextCatalogueB = deferred<typeof catalogue>();
    const profileB = deferred<WorkspaceProfile>();
    const list = vi.spyOn(api.catalogue, 'list').mockResolvedValueOnce(catalogueA);
    if (pending) {
      list.mockReturnValueOnce(pendingCatalogueA.promise);
    }
    list.mockReturnValue(nextCatalogueB.promise);
    const getProfile = vi.fn<() => Promise<WorkspaceProfile>>().mockResolvedValueOnce(profile('A')).mockReturnValue(profileB.promise);
    component = mountWorkspace(ConnectorsPage, { target: document.body, props: {
      get accountIdentity(): HeaderAccountIdentityState { return inputs.identity; },
      createApi: () => api,
      createPersonalApi: () => new InMemoryPersonalConnectionsApi([]),
      createWorkspaceApi: () => ({ profile: { get: getProfile } })
    } }, '/connectors');
    await afterPendingUpdates(() => expect(document.body.textContent).toContain('Account A connector'));
    const container = document.querySelector('.page-container');
    expect(container).not.toBeNull();
    const header = container!.querySelector('header');
    expect(header?.querySelector('h1')?.textContent).toBe('Connectors');
    expect(container!.querySelector('.page-container-actions')).toBeNull();
    const workspace = document.querySelector('[aria-label="Your connector workspace"]');
    expect(workspace).not.toBeNull();
    expect(container!.querySelector('.page-container-content')?.contains(workspace)).toBe(true);
    expect(workspace!.contains(header)).toBe(false);
    expect(document.querySelector('a[href="/admin/connectors"]')).not.toBeNull();
    if (pending) {
      window.dispatchEvent(new Event('focus'));
      await afterPendingUpdates(() => expect(list).toHaveBeenCalledTimes(2));
    }
    const readsBeforeTransition = pending ? 2 : 1;
    const catalogueSignalA = list.mock.calls[readsBeforeTransition - 1][0];
    inputs.replace(destination === 'B' ? identity('B') : { kind: 'hidden' });
    await tick();
    expect(catalogueSignalA?.aborted).toBe(true);
    expect(document.querySelector('.page-container')).toBe(container);
    expect(container!.querySelector('header')).toBe(header);
    expect(document.body.textContent).not.toContain('Account A connector');
    expect(document.querySelector('a[href="/admin/connectors"]')).toBeNull();
    expect(document.querySelector('[aria-label="Workspace sidebar"]')?.textContent).not.toContain('Account A');
    pendingCatalogueA.resolve(catalogueA);
    await tick();
    expect(document.body.textContent).not.toContain('Account A connector');
    if (destination === 'hidden') {
      expect(getProfile).toHaveBeenCalledTimes(1);
      window.dispatchEvent(new Event('focus'));
      await tick();
      expect(list).toHaveBeenCalledTimes(readsBeforeTransition);
      return;
    }
    expect(getProfile).toHaveBeenCalledTimes(2);
    expect(list).toHaveBeenCalledTimes(readsBeforeTransition + 1);
    profileB.resolve(profile('B'));
    nextCatalogueB.resolve(catalogueB);
    await afterPendingUpdates(() => expect(document.body.textContent).toContain('Account B connector'));
    expect(document.querySelector('[aria-label="Workspace sidebar"]')?.textContent).toContain('Account B');
  });

  test.each(['B', 'hidden'] as const)('late prior profile A cannot override a parent %s epoch', async (destination): Promise<void> => {
    const inputs = new DashboardIdentityProps(identity('A'));
    const profileA = deferred<WorkspaceProfile>();
    const profileB = deferred<WorkspaceProfile>();
    const pendingCatalogueA = deferred<typeof catalogue>();
    const api = new InMemoryDashboardApi(catalogueA);
    const list = vi.spyOn(api.catalogue, 'list').mockReturnValueOnce(pendingCatalogueA.promise).mockResolvedValue(catalogueB);
    const getProfile = vi.fn<() => Promise<WorkspaceProfile>>().mockReturnValueOnce(profileA.promise).mockReturnValue(profileB.promise);
    component = mountWorkspace(ConnectorsPage, { target: document.body, props: {
      get accountIdentity(): HeaderAccountIdentityState { return inputs.identity; },
      createApi: () => api,
      createPersonalApi: () => new InMemoryPersonalConnectionsApi([]),
      createWorkspaceApi: () => ({ profile: { get: getProfile } })
    } }, '/connectors');
    await afterPendingUpdates(() => expect(getProfile).toHaveBeenCalledTimes(1));
    inputs.replace(destination === 'B' ? identity('B') : { kind: 'hidden' });
    await tick();
    profileA.resolve(profile('A'));
    pendingCatalogueA.resolve(catalogueA);
    await tick();
    expect(document.querySelector('[aria-label="Workspace sidebar"]')?.textContent).not.toContain('Account A');
    expect(document.body.textContent).not.toContain('Account A connector');
    expect(document.querySelector('a[href="/admin/connectors"]')).toBeNull();
    expect(list).toHaveBeenCalledTimes(destination === 'B' ? 2 : 1);
    if (destination === 'hidden') {
      expect(getProfile).toHaveBeenCalledTimes(1);
      return;
    }
    profileB.resolve(profile('B'));
    await afterPendingUpdates(() => expect(document.querySelector('[aria-label="Workspace sidebar"]')?.textContent).toContain('Account B'));
    await afterPendingUpdates(() => expect(document.body.textContent).toContain('Account B connector'));
  });

  test.each(['pending', 'loaded'] as const)('resolved profile B fences %s catalogue A', async (initialPhase): Promise<void> => {
    const profileB = deferred<WorkspaceProfile>();
    const catalogueReadA = deferred<typeof catalogue>();
    const catalogueReadB = deferred<typeof catalogue>();
    const api = new InMemoryDashboardApi(catalogueA);
    const list = vi.spyOn(api.catalogue, 'list').mockReturnValueOnce(catalogueReadA.promise).mockReturnValue(catalogueReadB.promise);
    component = mountWorkspace(ConnectorsPage, { target: document.body, props: {
      accountIdentity: identity('A'),
      createApi: () => api,
      createPersonalApi: () => new InMemoryPersonalConnectionsApi([]),
      createWorkspaceApi: () => ({ profile: { get: () => profileB.promise } })
    } }, '/connectors');
    await afterPendingUpdates(() => expect(list).toHaveBeenCalledTimes(1));
    const signalA = list.mock.calls[0][0];
    if (initialPhase === 'loaded') {
      catalogueReadA.resolve(catalogueA);
      await afterPendingUpdates(() => expect(document.body.textContent).toContain('Account A connector'));
    }
    profileB.resolve(profile('B'));
    await afterPendingUpdates(() => expect(list).toHaveBeenCalledTimes(2));
    expect(signalA?.aborted).toBe(true);
    expect(document.body.textContent).not.toContain('Account A connector');
    catalogueReadA.resolve(catalogueA);
    await tick();
    expect(document.body.textContent).not.toContain('Account A connector');
    catalogueReadB.resolve(catalogueB);
    await afterPendingUpdates(() => expect(document.body.textContent).toContain('Account B connector'));
    expect(document.querySelector('[aria-label="Workspace sidebar"]')?.textContent).toContain('Account B');
  });
});
