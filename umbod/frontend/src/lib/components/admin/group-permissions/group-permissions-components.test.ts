import { render } from 'svelte/server';
import { Window } from 'happy-dom';
import { describe, expect, test, vi } from 'vitest';
vi.mock('#lib/components/feedback/index.js', () => ({ useToast: (): object => ({}) }));
import GroupPermissionsManager from './GroupPermissionsManager.svelte';
import { InMemoryGroupPermissionsLoader } from './group-permissions-loader';

const loader = new InMemoryGroupPermissionsLoader(new Map(), []);
import { GroupPermissionsState, type GroupPermissionsInitialData } from './group-permissions-state.svelte';


const initialData = (): GroupPermissionsInitialData => ({
  groups: [{ groupId: 'team', label: 'Team label', description: 'Shared team description', revision: 2 }],
  preloadedGroup: {
    groupId: 'team',
    connectorIds: ['unpublished', 'available'],
    capabilities: [{ connectorId: 'capability-only', kind: 'tool', key: 'saved-tool' }]
  },
  assignableTargets: [{ id: 'available', displayName: 'Available server', description: '', capabilities: [] }],
  exactMatchGuidance: ''
});

describe('unavailable saved grant presentation', () => {
  test('personal tools are editable without implying connector access', (): void => {
    const data = initialData();
    data.preloadedGroup = { groupId: 'team', connectorIds: [], capabilities: [] };
    data.assignableTargets = [{
      id: 'personal', displayName: 'Dinero', description: '', personal: true,
      capabilities: [{ kind: 'tool', key: 'Draft', label: 'Draft', description: '' }]
    }];
    const state = new GroupPermissionsState(data, null, null, loader);
    state.toggleConnectorExpansion('personal');
    const document = new Window().document;
    document.body.innerHTML = render(GroupPermissionsManager, { props: { state } }).body;
    expect(document.body.textContent).toContain('Tool permissions do not grant connector access');
    expect(document.querySelector('input[aria-label="Draft permission"]:not([disabled])')).not.toBeNull();
  });

  test('keeps catalogue guidance out of the permission editor', (): void => {
    const data = initialData();
    data.preloadedGroup = { groupId: 'team', connectorIds: [], capabilities: [] };
    const body = render(GroupPermissionsManager, { props: { state: new GroupPermissionsState(data, null, null, loader) } }).body;
    expect(body).not.toContain('Groups are shared with filesystem access');
    expect(body).not.toContain('Registration alone grants no access');
    expect(body).not.toContain('Delete group');
    expect(body).toContain('aria-label="Access to Available server"');
    expect(body).not.toContain('Unavailable connectors');
  });

  test('labels unavailable connector and capability-only grants with explicit staging buttons and native save form', (): void => {
    const state = new GroupPermissionsState(initialData(), null, null, loader);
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

  test('does not invent saved grants when all selected targets are assignable', (): void => {
    const data = initialData();
    data.preloadedGroup = { groupId: 'team', connectorIds: ['available'], capabilities: [] };
    const body = render(GroupPermissionsManager, { props: { state: new GroupPermissionsState(data, null, null, loader) } }).body;
    expect(body).not.toContain('Unavailable connectors');
    expect(body).toContain('aria-label="Access to Available server"');
  });

  test('keeps long identifiers in the accessible name rather than the nonwrapping button text', (): void => {
    const data = initialData();
    const connectorId = 'unavailable-'.repeat(50);
    data.preloadedGroup = { groupId: 'team', connectorIds: [connectorId], capabilities: [] };
    const body = render(GroupPermissionsManager, { props: { state: new GroupPermissionsState(data, null, null, loader) } }).body.replace(/<!--.*?-->/g, '');
    expect(body).toContain(`aria-label="Remove saved grants for ${connectorId}"`);
    expect(body).toContain('>Remove saved grants</button>');
    expect(body).not.toContain('>Remove saved grants for ');
  });

  test('does not offer cleanup without ready selected detail', (): void => {
    const data = initialData();
    data.preloadedGroup = null;
    const body = render(GroupPermissionsManager, { props: { state: new GroupPermissionsState(data, null, null, loader) } }).body;
    expect(body).not.toContain('Unavailable connectors');
    expect(body).not.toContain('Remove saved grants');
  });
});
