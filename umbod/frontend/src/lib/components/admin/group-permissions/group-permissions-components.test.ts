import { render } from 'svelte/server';
import { Window } from 'happy-dom';
import { describe, expect, test, vi } from 'vitest';
vi.mock('#lib/components/feedback/index.js', () => ({ useToast: (): object => ({}) }));
import GroupPermissionsManager from './GroupPermissionsManager.svelte';
import { GroupPermissionsState } from './group-permissions-state.svelte';
import { connectorDefaults, recipient, InMemoryGroupPermissionsLoader, loadedGroupEditor, type GroupEditorData } from './group-editor.test-support';

const initialData = (): GroupEditorData => ({
  snapshot: {
    groupId: 'team',
    connectorIds: ['unpublished', 'available'],
    capabilities: [{ connectorId: 'capability-only', kind: 'tool', key: 'saved-tool' }]
  },
  assignableTargets: [{ ...connectorDefaults, id: 'available', displayName: 'Available server', capabilities: [] }],
});

describe('unavailable saved grant presentation', () => {
  test('personal tools are editable without implying connector access', async (): Promise<void> => {
    const data = initialData();
    data.snapshot = { groupId: 'team', connectorIds: [], capabilities: [] };
    data.assignableTargets = [{
      ...connectorDefaults, id: 'personal', displayName: 'Dinero', personal: true,
      capabilities: [{ kind: 'tool', key: 'Draft', label: 'Draft', description: '' }]
    }];
    const state = await loadedGroupEditor(data);
    state.toggleConnectorExpansion('personal');
    const document = new Window().document;
    document.body.innerHTML = render(GroupPermissionsManager, { props: { state } }).body;
    expect(document.body.textContent).toContain('Tool permissions do not grant connector access');
    expect(document.querySelector('input[aria-label="Draft permission"]:not([disabled])')).not.toBeNull();
  });

  test('keeps catalogue guidance out of the permission editor', async (): Promise<void> => {
    const data = initialData();
    data.snapshot = { groupId: 'team', connectorIds: [], capabilities: [] };
    const body = render(GroupPermissionsManager, { props: { state: await loadedGroupEditor(data) } }).body;
    expect(body).not.toContain('Groups are shared with filesystem access');
    expect(body).not.toContain('Registration alone grants no access');
    expect(body).not.toContain('Delete group');
    expect(body).toContain('aria-label="Access to Available server"');
    expect(body).not.toContain('Unavailable connectors');
  });

  test('labels unavailable connector and capability-only grants with explicit staging buttons and native save form', async (): Promise<void> => {
    const state = await loadedGroupEditor(initialData());
    const body = render(GroupPermissionsManager, { props: { state } }).body.replace(/<!--.*?-->/g, '');
    expect(body).toContain('aria-labelledby="unavailable-connector-grants-heading"');
    expect(body).toContain('Unavailable connectors');
    expect(body).toContain('Removals apply after Save permissions');
    const document = new Window().document;
    document.body.innerHTML = body;
    for (const connectorId of ['unpublished', 'capability-only']) {
      const button = document.querySelector(`button[aria-label="Remove saved grants for ${connectorId}"]`);
      expect(button?.getAttribute('type')).toBe('button');
      expect(button?.textContent).toBe('Remove saved grants');
    }
    expect(body).not.toContain('Remove saved grants for available');
    expect(body).not.toContain('Remove saved grants for unknown');
    expect(body).toContain('aria-label="Access to Available server"');
    expect(body).toContain('<form');
    expect(body).toMatch(/<button[^>]*type="submit"/);
    expect(body).not.toContain('data-operation=');
    expect(body).not.toContain('name="permissionSet"');
    expect(body).toContain('Save permissions');
    expect(body).not.toContain('Republish');
  });

  test('does not invent saved grants when all selected targets are assignable', async (): Promise<void> => {
    const data = initialData();
    data.snapshot = { groupId: 'team', connectorIds: ['available'], capabilities: [] };
    const body = render(GroupPermissionsManager, { props: { state: await loadedGroupEditor(data) } }).body;
    expect(body).not.toContain('Unavailable connectors');
    expect(body).toContain('aria-label="Access to Available server"');
  });

  test('keeps long identifiers in the accessible name rather than the nonwrapping button text', async (): Promise<void> => {
    const data = initialData();
    const connectorId = 'unavailable-'.repeat(50);
    data.snapshot = { groupId: 'team', connectorIds: [connectorId], capabilities: [] };
    const body = render(GroupPermissionsManager, { props: { state: await loadedGroupEditor(data) } }).body.replace(/<!--.*?-->/g, '');
    expect(body).toContain(`aria-label="Remove saved grants for ${connectorId}"`);
    expect(body).toContain('>Remove saved grants</button>');
    expect(body).not.toContain('>Remove saved grants for ');
  });

  test('does not offer cleanup without ready selected detail', (): void => {
    const state = new GroupPermissionsState(recipient(), new InMemoryGroupPermissionsLoader(new Map(), []), { patchGroupConnectors: vi.fn() });
    const body = render(GroupPermissionsManager, { props: { state } }).body;
    expect(body).not.toContain('Unavailable connectors');
    expect(body).not.toContain('Remove saved grants');
    state.dispose();
  });
});
