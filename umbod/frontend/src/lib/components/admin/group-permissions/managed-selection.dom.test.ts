import { expect, it, vi } from 'vitest';
import type { PermissionTargets, TargetSkillGrantView } from '#lib/admin/permission-targets.js';
import { accessPaths } from '#lib/workspace/access-navigation.js';
import { GroupPermissionsRouteState } from './group-permissions-route-state.svelte';
import { ManagedSelection } from './managed-selection.svelte';
import { catalogue } from './permission-catalogue.test-support.js';
import { categoryLinks, composePickers, type ManagedPresentation } from './target-pickers.js';

const presentation = {
  kind: 'service_test', heading: 'Services', label: 'Service',
  management: accessPaths.groups, emptyKey: 'services',
  directory: () => ({
    list: () => Promise.resolve([{ id: 'a'.repeat(32), label: 'Service', description: '', issue: null }]),
    labels: () => Promise.resolve(() => 'Service owners')
  }),
  valid: (id) => /^[a-f0-9]{32}$/.test(id),
  href: (tab, id) => `${accessPaths[tab]}?${id === null ? 'services' : 'service_test=' + id}`
} satisfies ManagedPresentation;

it('binds a third picker and its own directory to all shared editors without any agent API', async (): Promise<void> => {
  const id = 'a'.repeat(32);
  const pickers = composePickers({ targets: [{ ...catalogue.targets[0], kind: presentation.kind }] }, [presentation]);
  const [service] = pickers.available;
  if (!('directory' in service)) throw new Error('Missing service picker');
  const target = { kind: service.kind, target_id: id };
  const url = new URL(service.href('skills', id), 'https://umbod.test');
  const route = new GroupPermissionsRouteState(() => url, () => pickers);
  expect(route.selection).toEqual({ picker: service, id, valid: true });
  expect(categoryLinks(service, id).map((link) => link.href)).toEqual([service.href('connectors', id), service.href('skills', id), service.href('filesystem', id), service.href('tool-exposure', id)]);
  const ref = { source_id: '28e5381a-5e82-4caa-a404-67139d683335', name: 'review' };
  const snapshot: TargetSkillGrantView = {
    target, can_edit: true, etag: 'a'.repeat(64), enabled: false, requires_opt_in: true, direct: [], effective: [],
    inherited: [{ group_id: 'team', instance_id: 'b'.repeat(32), skills: [ref] }],
    items: [{ ...ref, source_label: 'One', description: 'Review code.' }]
  };
  const files = { target, requires_opt_in: true, etag: snapshot.etag, enabled: false, node_share_control: false, node_shares_enabled: true, can_edit: true, namespaces: [] };
  const api = {
    filesystemGrants: vi.fn<PermissionTargets['filesystemGrants']>().mockResolvedValue(files),
    replaceFilesystemGrants: vi.fn<PermissionTargets['replaceFilesystemGrants']>().mockResolvedValue({ ...files, enabled: true }),
    toolExposure: vi.fn<PermissionTargets['toolExposure']>().mockResolvedValue({
      target, etag: snapshot.etag, enabled: false, requires_opt_in: true, can_edit: true, overrides: [], providers: []
    }),
    replaceToolExposure: vi.fn<PermissionTargets['replaceToolExposure']>().mockResolvedValue({
      target, etag: 'b'.repeat(64), enabled: true, requires_opt_in: true, can_edit: true, overrides: [], providers: []
    }),
    skillGrants: vi.fn<PermissionTargets['skillGrants']>().mockResolvedValue(snapshot),
    replaceSkillGrants: vi.fn<PermissionTargets['replaceSkillGrants']>().mockResolvedValue({ ...snapshot, enabled: true, effective: [ref], can_edit: false }),
    connectorGrants: vi.fn<PermissionTargets['connectorGrants']>().mockResolvedValue({ target, revision: 1, direct: [], inherited: [] }),
    replaceConnectorGrants: vi.fn<PermissionTargets['replaceConnectorGrants']>()
  };
  const dependencies = {
    api,
    directory: presentation.directory(),
    loader: { loadConnectorInventory: () => Promise.resolve({ targets: [], summaries: [] }) },
    sources: { list: () => Promise.resolve([]) }
  };
  const filesystem = new ManagedSelection(service, id, 'filesystem', dependencies);
  const exposure = new ManagedSelection(service, id, 'tool-exposure', dependencies);
  const skills = new ManagedSelection(service, route.selection.id, route.activeTab, dependencies);
  const connectors = new ManagedSelection(service, id, 'connectors', dependencies);
  try {
    await skills.retry();
    await vi.waitFor(() => expect(skills.skills?.view.kind).toBe('ready'));
    expect(api.skillGrants).toHaveBeenCalledExactlyOnceWith(target);
    expect(api.connectorGrants).not.toHaveBeenCalled();
    const editor = skills.skills;
    if (editor?.view.kind !== 'ready') throw new Error('Skills not ready');
    const skill = editor.view.sources[0].skills[0];
    editor.setEnabled(true);
    expect(editor.statusFor(skill)).toBe('Effective · Inherited from Service owners');
    await editor.save();
    expect(api.replaceSkillGrants).toHaveBeenCalledExactlyOnceWith(target, { expected_etag: snapshot.etag, enabled: true, direct: [] });
    expect(editor.canEdit).toBe(false);
    await connectors.retry();
    await vi.waitFor(() => expect(connectors.connectors?.editorStatus).toBe('ready'));
    expect(api.connectorGrants).toHaveBeenCalledExactlyOnceWith(target);
    await filesystem.retry();
    await vi.waitFor(() => expect(filesystem.namespaces?.ready).toBe(true));
    expect(api.filesystemGrants).toHaveBeenCalledExactlyOnceWith(target);
    const namespaces = filesystem.namespaces;
    if (!namespaces) throw new Error('Filesystem not ready');
    namespaces.setNodeSharesEnabled(false);
    expect(namespaces.hasUnsavedChanges).toBe(false);
    namespaces.setEnabled(true);
    await namespaces.savePermissions();
    expect(api.replaceFilesystemGrants).toHaveBeenCalledExactlyOnceWith(target, {
      expected_etag: snapshot.etag, enabled: true, node_shares_enabled: true, direct: []
    });
    expect(filesystem.dirty).toBe(false);
    await exposure.retry();
    await vi.waitFor(() => expect(exposure.exposure?.ready).toBe(true));
    expect(api.toolExposure).toHaveBeenCalledExactlyOnceWith(target);
    const modes = exposure.exposure;
    if (!modes) throw new Error('Exposure not ready');
    modes.setEnabled(true);
    await modes.save();
    expect(api.replaceToolExposure).toHaveBeenCalledExactlyOnceWith(target, { expected_etag: snapshot.etag, enabled: true, overrides: [] });
    expect(exposure.dirty).toBe(false);
  } finally {
    filesystem.dispose();
    exposure.dispose();
    skills.dispose();
    connectors.dispose();
  }
});
