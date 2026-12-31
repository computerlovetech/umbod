import { afterEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import type { AgentTokens } from '#lib/admin/agent-tokens/port.js';
import type { AgentTokenMetadata } from '#lib/admin/agent-tokens/domain/schemas.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { TargetConnectorGrantView, PermissionTargets } from '#lib/admin/permission-targets.js';
import { ManagedConnectors } from './managed-connectors.svelte';
import { ManagedSelection } from './managed-selection.svelte';
import { managedPicker } from './permission-catalogue.test-support.js';
import { agents, sourceLabels } from './target-pickers.js';
import GroupPermissionsManager from './GroupPermissionsManager.svelte';
import { connectorDefaults, InMemoryGroupPermissionsLoader } from './group-editor.test-support';

vi.mock('#lib/components/feedback/index.js', () => ({ useToast: (): object => ({}) }));

const memberships = [{ group_id: 'a', instance_id: 'first' }, { group_id: 'b', instance_id: 'second' }];
const agent: AgentTokenMetadata = {
  agent_id: 'a'.repeat(32), credential_id: 'b'.repeat(32), display_name: 'Support', status: 'active',
  memberships, stale_memberships: [], revision: 1, expires_at: null
};
const read = { connector_id: 'reports', capability_kind: 'tool', capability_key: 'read' } as const;
const orphan = { ...read, connector_id: 'removed' };
const target = { kind: 'agent', target_id: agent.agent_id };
const view: TargetConnectorGrantView = {
  target, revision: 3, direct: [read, orphan],
  inherited: memberships.map((pair) => ({ ...pair, capabilities: [read] }))
};

function setup(requested: string | null = agent.agent_id): {
  editor: ManagedConnectors;
  selection: ManagedSelection;
  list: ReturnType<typeof vi.fn<AgentTokens['list']>>;
  grants: ReturnType<typeof vi.fn<PermissionTargets['connectorGrants']>>;
  replace: ReturnType<typeof vi.fn<PermissionTargets['replaceConnectorGrants']>>;
} {
  const list = vi.fn<AgentTokens['list']>().mockResolvedValue([agent]);
  const grants = vi.fn<PermissionTargets['connectorGrants']>().mockResolvedValue(view);
  const replace = vi.fn<PermissionTargets['replaceConnectorGrants']>().mockResolvedValue({ ...view, revision: 4, direct: [orphan] });
  const targets = new InMemoryGroupPermissionsLoader(new Map(), [{
    ...connectorDefaults, id: 'reports', displayName: 'Reports',
    capabilities: [
      { kind: 'tool', key: 'read', label: 'Read', description: '' },
      { kind: 'prompt', key: 'read', label: 'Summarize', description: '' },
      { kind: 'resource', key: 'reports://*', label: 'Wildcard', description: '' }
    ]
  }, { ...connectorDefaults, id: 'personal', displayName: 'Personal', personal: true, capabilities: [{ kind: 'tool', key: 'read', label: 'Read', description: '' }] }]);
  const options = [
    { group_id: 'a', instance_id: 'old', label: 'Wrong instance' },
    { ...memberships[0], label: 'Operators' }, { ...memberships[1], label: 'Readers' }
  ];
  const api = { filesystemGrants: vi.fn(), replaceFilesystemGrants: vi.fn(), connectorGrants: grants, replaceConnectorGrants: replace, skillGrants: vi.fn(), replaceSkillGrants: vi.fn(), toolExposure: vi.fn(), replaceToolExposure: vi.fn() };
  const editor = new ManagedConnectors(target, sourceLabels(options), api, targets);
  const selection = new ManagedSelection(managedPicker(agents.kind), requested, 'connectors', {
    directory: agents.directory({ agentTokens: { list }, groups: { list: () => Promise.resolve(options.map((entry) => ({ ...entry, revision: 1, description: '' }))) } }),
    api, loader: targets, sources: { list: vi.fn() }
  });
  return { editor, selection, list, grants, replace };
}

let component: ReturnType<typeof mount> | undefined;
afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
});

function control<T extends HTMLElement>(selector: string): T {
  const element = document.querySelector<T>(selector);
  if (!element) throw new Error(`Missing control: ${selector}`);
  return element;
}

describe('agent connector permissions', (): void => {
  it('keeps exact sources and orphan grants after removing a direct grant through the shared controls', async (): Promise<void> => {
    const { editor, replace } = setup();
    await editor.retrySelection();
    component = mount(GroupPermissionsManager, { target: document.body, props: { state: editor } });
    flushSync(() => control('button[aria-label="Capabilities for Reports"]').click());
    expect(document.body.textContent).not.toContain('Personal');
    expect(document.body.textContent).not.toContain('Wildcard');
    expect(document.body.textContent).toContain('removed');
    const direct = control<HTMLInputElement>('input[aria-label="Read direct permission"]');
    expect(direct.checked).toBe(true);
    const all = control<HTMLInputElement>('input[aria-label="All direct capabilities for Reports"]');
    expect(all.indeterminate).toBe(true);
    flushSync(() => all.click());
    expect(document.body.textContent).toContain('2/2 direct');
    flushSync(() => all.click());
    expect(document.body.textContent).toContain('0/2 direct');
    expect(document.body.textContent).toContain('1/2 effective');
    flushSync(() => direct.click());
    expect(document.body.textContent).toContain('Effective · Direct · Inherited from Operators, Readers');
    flushSync(() => direct.click());
    flushSync(() => control('button[aria-label="Save permissions"]').click());
    await vi.waitFor(() => expect(editor.hasUnsavedChanges).toBe(false));
    expect(replace).toHaveBeenCalledExactlyOnceWith(target, { expected_revision: 3, direct: [orphan] });
    expect(control<HTMLInputElement>('input[aria-label="Read direct permission"]').checked).toBe(false);
    expect(document.body.textContent?.replace(/\s+/g, ' ')).toContain('Effective · Inherited from Operators, Readers');
    expect(document.body.textContent).toContain('1/2 effective');
  });

  it('disambiguates identical names by permanent ID and discards direct changes without copying inherited grants', async (): Promise<void> => {
    const { selection, list, grants, replace } = setup();
    const other = { ...agent, agent_id: 'c'.repeat(32) };
    list.mockResolvedValueOnce([other, agent]);
    grants.mockResolvedValueOnce({ ...view, direct: [orphan] });
    await selection.retry();
    const editor = selection.connectors;
    if (!editor) throw new Error('Missing connector editor');
    await vi.waitFor(() => expect(editor.editorStatus).toBe('ready'));
    expect(selection.entries.map((entry) => entry.description)).toEqual([other.agent_id, agent.agent_id]);
    expect(grants).toHaveBeenCalledExactlyOnceWith(target);
    editor.setCapabilityPermissions('reports', editor.connectors[0].capabilities, true);
    editor.setCapabilityPermission(editor.orphans[0], false);
    expect(editor.hasUnsavedChanges).toBe(true);
    editor.discardSelectedDraft();
    expect(editor.orphans).toEqual([{ connectorId: 'removed', kind: 'tool', key: 'read' }]);
    expect(editor.capabilityIsGranted({ connectorId: 'reports', kind: 'tool', key: 'read' })).toBe(false);
    expect(editor.grantedCapabilityCount('reports')).toBe(1);
    expect(editor.hasUnsavedChanges).toBe(false);
    await editor.save();
    expect(replace).not.toHaveBeenCalled();
  });

  it('ignores a late save when its account or selected target has been disposed', async (): Promise<void> => {
    const { editor, replace } = setup();
    await editor.retrySelection();
    const pending = Promise.withResolvers<TargetConnectorGrantView>();
    replace.mockReturnValueOnce(pending.promise);
    editor.setCapabilityPermission(editor.orphans[0], false);
    const saving = editor.save();
    expect(editor.saving).toBe(true);
    editor.dispose();
    pending.resolve({ ...view, revision: 4, direct: [] });
    expect(await saving).toBe(false);
    expect(editor.capabilityIsGranted({ connectorId: 'reports', kind: 'tool', key: 'read' })).toBe(true);
    expect(editor.canSave).toBe(false);
  });

  it('bulk writes only assignable direct refs and requires reload on a conflict', async (): Promise<void> => {
    const { editor, replace } = setup();
    await editor.retrySelection();
    editor.setCapabilityPermissions('removed', [{ kind: 'tool', key: 'read' }], false);
    editor.setCapabilityPermissions('reports', editor.connectors[0].capabilities, true);
    replace.mockRejectedValueOnce(new HttpError(409, 'Conflict', null));
    await editor.save();
    expect(replace).toHaveBeenCalledExactlyOnceWith(target, {
      expected_revision: 3, direct: [read, { ...read, capability_kind: 'prompt' }]
    });
    expect(editor.saveMessage).toContain('Reload');
    expect(editor.canSave).toBe(false);
    await editor.save();
    expect(replace).toHaveBeenCalledTimes(1);
    expect(editor.hasUnsavedChanges).toBe(true);
    await editor.retrySelection();
    expect(editor.hasUnsavedChanges).toBe(false);
    expect(editor.conflict).toBe(false);
  });

  it('never activates late responses after the owner is disposed', async (): Promise<void> => {
    const { editor, grants } = setup();
    const previous = Promise.withResolvers<TargetConnectorGrantView>();
    grants.mockReturnValueOnce(previous.promise);
    const loading = editor.retrySelection();
    await vi.waitFor(() => expect(grants).toHaveBeenCalledOnce());
    editor.dispose();
    previous.resolve(view);
    await loading;
    expect(editor.editorStatus).not.toBe('ready');
    expect(editor.canSave).toBe(false);
  });

  it('does not stage or submit grants after a failed or mismatched response', async (): Promise<void> => {
    const { editor, grants, replace } = setup();
    grants.mockRejectedValueOnce(new Error('Unavailable')).mockResolvedValueOnce({ ...view, target: { ...target, kind: 'other' } });
    await editor.retrySelection();
    expect(editor.editorError).toBe('Connector permissions could not be loaded.');
    await editor.retrySelection();
    expect(editor.editorError).toBe('This permission target is unavailable.');
    editor.setCapabilityPermissions('reports', [{ kind: 'tool', key: 'read' }], true);
    await editor.save();
    expect(replace).not.toHaveBeenCalled();
  });

  it('distinguishes empty lists, invalid links and stale memberships without reading grants', async (): Promise<void> => {
    const { selection, list, grants } = setup(null);
    list.mockResolvedValueOnce([]);
    await selection.retry();
    expect(selection.status).toBe('empty');
    list.mockResolvedValueOnce([{ ...agent, stale_memberships: memberships }]);
    await selection.retry();
    expect(selection.issue).toContain('Repair stale memberships');
    expect(grants).not.toHaveBeenCalled();
    const invalid = setup('missing');
    await invalid.selection.retry();
    expect(invalid.selection.issue).toBe('This agent is unavailable.');
    expect(invalid.grants).not.toHaveBeenCalled();
  });
});
