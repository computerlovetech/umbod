import { expect, test, vi } from 'vitest';
import { InMemoryNamespaceAdministration } from '../../../../../tests/support/filesystem/in-memory-namespace-administration';
import { GroupPermissionsRouteState } from './group-permissions-route-state.svelte';
import { createWorkspace } from './workspace.test-support';

const filesystemUrl = (): URL => new URL('https://umbod.test/admin/access/permissions/filesystem?group=b');

test('activating the workspace from the filesystem permissions URL loads connectors and no namespaces when the filesystem is off', async (): Promise<void> => {
  const namespaces = new InMemoryNamespaceAdministration([], ['a', 'b']);
  const list = vi.spyOn(namespaces, 'list');
  const { state, detail } = createWorkspace(undefined, namespaces);
  const route = new GroupPermissionsRouteState(filesystemUrl, (): boolean => false);
  try {
    expect(route.activeTab).toBe('connectors');
    state.activate(route.activeTab, route.requestedGroupId);
    await vi.waitFor(() => expect(state.connectors?.editorStatus).toBe('ready'));
    expect(detail).toHaveBeenCalledExactlyOnceWith('b', expect.any(AbortSignal));
    expect(list).not.toHaveBeenCalled();
  } finally {
    state.dispose();
  }
});

test('the filesystem permissions URL still selects the filesystem editor when the filesystem is on', async (): Promise<void> => {
  const namespaces = new InMemoryNamespaceAdministration([], ['a', 'b']);
  const list = vi.spyOn(namespaces, 'list');
  const { state } = createWorkspace(undefined, namespaces);
  const route = new GroupPermissionsRouteState(filesystemUrl);
  try {
    expect(route.activeTab).toBe('filesystem');
    expect(route.description).toBe('Choose a group to manage connector permissions and shared namespace access.');
    state.activate(route.activeTab, route.requestedGroupId);
    await vi.waitFor(() => expect(list).toHaveBeenCalledOnce());
  } finally {
    state.dispose();
  }
});
