import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import type { ConnectorPermissionTarget } from '#lib/admin/group-permissions.js';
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
  }, null, 'a');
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
