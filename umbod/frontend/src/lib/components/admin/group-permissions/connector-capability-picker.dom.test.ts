import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import type { ConnectorPermissionTarget } from '#lib/admin/group-permissions.js';
import ConnectorPermissionList from './ConnectorPermissionList.svelte';
import { InMemoryGroupPermissionsLoader } from './group-permissions-loader';
import ConnectorCapabilityPicker from './ConnectorCapabilityPicker.svelte';
import { GroupPermissionsState } from './group-permissions-state.svelte';

vi.mock('#lib/components/feedback/index.js', () => ({ useToast: (): object => ({}) }));

const connector: ConnectorPermissionTarget = {
  id: 'reports',
  displayName: 'Reports',
  description: '',
  capabilities: [
    { kind: 'tool', key: 'read', label: 'Read', description: 'View invoices' },
    { kind: 'tool', key: 'write', label: 'Write', description: 'Create reports' },
    { kind: 'resource', key: 'reports://all', label: 'Reports', description: 'All invoices' },
    { kind: 'resource_template', key: 'reports://{report id}', label: 'Report', description: 'One report' },
    { kind: 'prompt', key: 'read', label: 'Summary', description: 'Summarize invoices' }
  ]
};

let component: ReturnType<typeof mount>;

afterEach(async (): Promise<void> => {
  await unmount(component);
  document.body.replaceChildren();
});

function renderPicker(target: ConnectorPermissionTarget = connector): GroupPermissionsState {
  const state = new GroupPermissionsState({
    groups: [{ groupId: 'a', label: 'Operators', description: '', revision: 1 }],
    preloadedGroup: {
      groupId: 'a', groupInstance: 'instance-a', connectorIds: ['reports'],
      capabilities: [{ connectorId: 'reports', kind: 'tool', key: 'write' }]
    },
    assignableTargets: [target],
    exactMatchGuidance: ''
  }, null, 'a', new InMemoryGroupPermissionsLoader(new Map(), [target]));
  component = mount(ConnectorCapabilityPicker, { target: document.body, props: { state, connector: target } });
  flushSync();
  return state;
}

function control<T extends HTMLElement>(selector: string): T {
  const element = document.querySelector<T>(selector);
  if (!element) throw new Error(`Missing ${selector}`);
  return element;
}

function filter(value: string): void {
  const search = control<HTMLInputElement>('input[type=search]');
  search.value = value;
  flushSync(() => search.dispatchEvent(new Event('input', { bubbles: true })));
}

it('selects only existing managed tools and lets an administrator separately revoke an inert wildcard', (): void => {
  const id = 'sdk:ffde2caa-90a0-4b14-a533-71eff5238487';
  const target = { ...connector, id, capabilities: connector.capabilities.filter((item): boolean => item.kind === 'tool') };
  const initial = {
    groups: [{ groupId: 'a', label: 'Operators', description: '', revision: 1 }],
    preloadedGroup: { groupId: 'a', connectorIds: [id, 'sdk:legacy'], capabilities: [] },
    assignableTargets: [target, { ...connector, id: 'sdk:legacy', displayName: 'Legacy' }],
    exactMatchGuidance: ''
  };
  const state = new GroupPermissionsState(initial, null, 'a', new InMemoryGroupPermissionsLoader(new Map(), []));
  component = mount(ConnectorPermissionList, { target: document.body, props: { state } });
  flushSync();
  expect(document.querySelector('[aria-label="Access to Reports"]')).toBeNull();
  expect(control<HTMLInputElement>('[aria-label="Access to Legacy"]').checked).toBe(true);
  expect(state.connectorIsGranted(id)).toBe(false);
  expect(document.body.textContent).toContain('0/2 granted');
  flushSync((): void => control('[aria-label="Capabilities for Reports"]').click());
  const selectAll = control<HTMLInputElement>('[role=tabpanel]:not([hidden]) input[type=checkbox]');
  expect(selectAll.checked).toBe(false);
  expect(selectAll.indeterminate).toBe(false);
  flushSync((): void => selectAll.click());
  const capabilities = ['read', 'write'].map((key: string) => ({
    connector_id: id, capability_kind: 'tool', capability_key: key, permission_status: 'enabled'
  }));
  expect(JSON.parse(state.selectedPermissionChangesJson)).toEqual({ connectors: [], capabilities });
  flushSync((): void => control('[aria-label="Revoke legacy grant for Reports"]').click());
  expect(control<HTMLInputElement>('[aria-label="Read permission"]').checked).toBe(true);
  expect(JSON.parse(state.selectedPermissionChangesJson)).toEqual({
    connectors: [{ connector_id: id, permission_status: 'disabled' }], capabilities
  });
  const saved = state.selectedPermissionSet;
  if (!saved) throw new Error('Missing staged grants');
  const added = { kind: 'tool' as const, key: 'send', label: 'Send', description: '' };
  flushSync((): void => state.synchronizeServerData({
    ...initial, preloadedGroup: saved,
    assignableTargets: [{ ...target, capabilities: [...target.capabilities, added] }]
  }, null, 'a'));
  expect(control<HTMLInputElement>('[aria-label="Write permission"]').checked).toBe(true);
  expect(control<HTMLInputElement>('[aria-label="Send permission"]').checked).toBe(false);
  expect(document.body.textContent).toContain('2/3 granted');
  expect(state.hasUnsavedChanges).toBe(false);
});

it('snapshots every displayed managed kind without creating connector access', (): void => {
  const id = 'sdk:ffde2caa-90a0-4b14-a533-71eff5238487';
  const state = renderPicker({ ...connector, id });
  flushSync((): void => control<HTMLInputElement>('input[type=checkbox]').click());
  const changes = JSON.parse(state.selectedPermissionChangesJson) as unknown;
  const capabilities = connector.capabilities.map(({ kind, key }) => ({
    connector_id: id, capability_kind: kind, capability_key: key, permission_status: 'enabled'
  }));
  capabilities.sort((left, right) => left.capability_kind.localeCompare(right.capability_kind) || left.capability_key.localeCompare(right.capability_key));
  expect(changes).toEqual({ connectors: [], capabilities });
  expect(state.grantedCapabilityCount(id)).toBe(capabilities.length);
  const inactive = state.inactiveCapabilityGrants({ ...connector, id, capabilities: [] });
  expect(inactive.filter((item) => item.key === 'read').map((item) => item.kind)).toEqual(['tool', 'prompt']);
  state.setCapabilityPermission({ connectorId: id, kind: 'prompt', key: 'read' }, false);
  expect(state.capabilityIsGranted({ connectorId: id, kind: 'tool', key: 'read' })).toBe(true);
});

it('selects forty tools in one action without granting prompts or resources', (): void => {
  const extra = Array.from({ length: 38 }, (_, index) => ({
    kind: 'tool' as const, key: `read_${index}`, label: `Read ${index}`, description: ''
  }));
  const state = renderPicker({ ...connector, capabilities: [...connector.capabilities, ...extra] });
  const tools = control<HTMLInputElement>('[role=tabpanel]:not([hidden]) input[type=checkbox]');
  flushSync(() => tools.click());
  expect(state.grantedCapabilityCount('reports')).toBe(40);
  expect(state.selectedPermissionSet?.capabilities.every((grant) => grant.kind === 'tool')).toBe(true);
  expect(control<HTMLElement>('[role=tab][aria-selected=true]').textContent).toContain('40/40');
  expect(control<HTMLInputElement>('input[type=checkbox]').indeterminate).toBe(true);
});

it('limits select and clear to matching tools and keeps other grants intact', (): void => {
  const state = renderPicker();
  const master = control<HTMLInputElement>('input[type=checkbox]');
  const tools = control<HTMLInputElement>('[role=tabpanel]:not([hidden]) input[type=checkbox]');
  expect(master.indeterminate).toBe(true);
  expect(tools.indeterminate).toBe(true);
  filter(' INVOICES ');
  expect(tools.indeterminate).toBe(false);
  expect(document.querySelector('[aria-label="Write permission"]')).toBeNull();
  flushSync(() => tools.click());
  expect(tools.checked).toBe(true);
  expect(state.grantedCapabilityCount('reports')).toBe(2);
  expect(control<HTMLElement>('[role=tab][aria-selected=true]').textContent).toContain('2/2');
  flushSync(() => control('button:not([role=tab])').click());
  filter('');
  expect(control<HTMLInputElement>('[aria-label="Write permission"]').checked).toBe(true);
  expect(control<HTMLInputElement>('[aria-label="Read permission"]').checked).toBe(false);
  filter('nothing found');
  expect(tools.disabled).toBe(true);
  expect(control<HTMLButtonElement>('button:not([role=tab])').disabled).toBe(true);
});

it('applies the global selection across tabs despite search and groups templates with resources', (): void => {
  const state = renderPicker();
  filter('write');
  const master = control<HTMLInputElement>('input[type=checkbox]');
  flushSync(() => master.click());
  expect(state.grantedCapabilityCount('reports')).toBe(5);
  expect(master.checked).toBe(true);
  expect(master.indeterminate).toBe(false);
  flushSync(() => control('[role=tab][id$="-resources"]').click());
  expect(control<HTMLInputElement>('input[type=search]').value).toBe('');
  const template = control<HTMLInputElement>('[aria-label="Report permission"]');
  expect(template.id).toMatch(/^\S+$/);
  flushSync(() => template.click());
  expect(master.indeterminate).toBe(true);
  flushSync(() => control('button:not([role=tab])').click());
  expect(state.grantedCapabilityCount('reports')).toBe(3);
  expect(state.capabilityIsGranted({ connectorId: 'reports', kind: 'prompt', key: 'read' })).toBe(true);
});
