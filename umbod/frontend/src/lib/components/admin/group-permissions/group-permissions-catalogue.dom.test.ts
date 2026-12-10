import { afterEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import GroupPermissionsManager from './GroupPermissionsManager.svelte';
import { InMemoryGroupPermissionsLoader } from './group-permissions-loader';
import type { GroupPermissionSet } from '#lib/admin/group-permissions.js';
import { GroupPermissionsState, type GroupPermissionsInitialData } from './group-permissions-state.svelte';
import type { GroupPermissionsSaver } from './group-permissions-saver';

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
});

function initialData(): GroupPermissionsInitialData {
  return {
    groups: [
      { groupId: 'a', label: 'Operators', description: 'Original description', revision: 1 },
      { groupId: 'b', label: 'Readers', description: 'Reader description', revision: 1 }
    ],
    preloadedGroup: { groupId: 'a', groupInstance: 'instance-a', connectorIds: [], capabilities: [] },
    assignableTargets: [{ id: 'reports', displayName: 'Reports', description: '', capabilities: [] }],
    exactMatchGuidance: '', initialTarget: null, originHref: null
  };
}

describe('unavailable connector removal interactions', () => {
  it.each(['success', 'failure'] as const)('shows named removal-only entries and preserves unrelated grants on save %s', async (outcome): Promise<void> => {
    const initial = initialData();
    const saved: GroupPermissionSet = {
      groupId: 'a',
      connectorIds: ['retired', 'reports', 'other'],
      capabilities: [
        { connectorId: 'retired', kind: 'tool', key: 'search' },
        { connectorId: 'retired', kind: 'prompt', key: 'summarize' },
        { connectorId: 'reports', kind: 'tool', key: 'read' },
        { connectorId: 'other', kind: 'resource', key: 'file' }
      ]
    };
    initial.preloadedGroup = { ...saved, groupInstance: 'instance-a' };
    const canonical: GroupPermissionSet = {
      ...saved,
      connectorIds: ['reports', 'other'],
      capabilities: saved.capabilities.filter((capability) => capability.connectorId !== 'retired')
    };
    const loader = new InMemoryGroupPermissionsLoader(new Map([['a', { ...canonical, groupInstance: 'instance-a' }]]), initial.assignableTargets, [
      { id: 'retired', displayName: 'Retired search', publicationStatus: 'unpublished' }
    ]);
    const save = vi.fn<GroupPermissionsSaver['save']>(async () => {
      if (outcome === 'failure') throw new Error('Unavailable');
      return 'saved';
    });
    const state = new GroupPermissionsState(initial, null, null, loader, { save });
    const target = document.createElement('div');
    document.body.append(target);
    component = mount(GroupPermissionsManager, { target, props: { state } });
    await tick();
    const section = target.querySelector<HTMLElement>('section[aria-labelledby="unavailable-connector-grants-heading"]')!;
    expect(section).not.toBeNull();
    expect(section.textContent).toContain('Unavailable connectors');
    await vi.waitFor(() => expect(section.textContent).toContain('Unpublished'));
    expect(section.querySelector('input')).toBeNull();
    expect([...target.querySelectorAll('h3')].map((heading) => heading.textContent)).toEqual(['Unavailable connectors', 'Connectors']);
    const remove = section.querySelector<HTMLButtonElement>('button[aria-label="Remove saved grants for Retired search"]')!;
    expect(remove).not.toBeNull();
    const row = remove.closest('li')!;
    expect(row.textContent).toContain('retired');
    const submit = target.querySelector<HTMLButtonElement>('button[type="submit"]')!;
    expect(submit.disabled).toBe(true);
    remove.click();
    await tick();
    expect(section.querySelector('button[aria-label="Remove saved grants for Retired search"]')).toBeNull();
    expect(submit.disabled).toBe(false);
    submit.click();
    await vi.waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    await vi.waitFor(() => expect(state.saving).toBe(false));
    await tick();
    expect(save).toHaveBeenCalledWith('a', 'instance-a', {
      connectors: [{ connector_id: 'retired', permission_status: 'disabled' }],
      capabilities: [
        { connector_id: 'retired', capability_kind: 'prompt', capability_key: 'summarize', permission_status: 'disabled' },
        { connector_id: 'retired', capability_kind: 'tool', capability_key: 'search', permission_status: 'disabled' }
      ]
    });
    expect(state.selectedPermissionSet).toEqual(canonical);
    expect(target.querySelector('button[aria-label="Remove saved grants for Retired search"]')).toBeNull();
    if (outcome === 'success') {
      expect(target.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled).toBe(true);
      expect(state.hasUnsavedChanges).toBe(false);
      expect(state.groups.find((group) => group.groupId === 'a')).toEqual(canonical);
    } else {
      expect(target.querySelector('[role="status"]')?.getAttribute('aria-label')).toContain('Permissions could not be saved');
      expect(submit.disabled).toBe(false);
      expect(state.hasUnsavedChanges).toBe(true);
      expect(state.groups.find((group) => group.groupId === 'a')).toEqual(saved);
    }
    state.dispose();
  });
});

describe('inline connector access', () => {
  it('shows named columns with a radio group and capability action per connector', (): void => {
    const initial = initialData();
    initial.assignableTargets.push({ id: 'calendar', displayName: 'Shared Calendar', description: '', capabilities: [] });
    const state = new GroupPermissionsState(initial, null, null);
    component = mount(GroupPermissionsManager, { target: document.body, props: { state } });
    flushSync();

    const table = document.querySelector('[role="table"][aria-label="Connectors"]')!;
    expect([...table.querySelectorAll('[role="columnheader"]')].map((heading) => heading.textContent)).toEqual(['Connector', 'Access', 'Actions']);
    for (const name of ['Reports', 'Shared Calendar']) {
      const row = table.querySelector(`fieldset[aria-label="Access to ${name}"]`)?.closest('[role="row"]');
      expect(row?.querySelector('[role="rowheader"]')?.textContent).toContain(name);
      expect(row?.querySelector('[role="cell"] fieldset legend')).toBeNull();
      expect(row?.querySelector(`[role="cell"] button[aria-label="Capabilities for ${name}"]`)).not.toBeNull();
    }
    state.dispose();
  });

  it('shows decorative icons and falls back to initials without changing connector names', (): void => {
    const initial = initialData();
    const url = 'https://example.com/reports.svg';
    initial.assignableTargets[0].iconUrl = url;
    initial.assignableTargets.push({ id: 'calendar', displayName: 'Shared Calendar', description: '', iconUrl: '', capabilities: [] });
    const state = new GroupPermissionsState(initial, null, null);
    const target = document.createElement('div');
    document.body.append(target);
    component = mount(GroupPermissionsManager, { target, props: { state } });
    flushSync();

    const reportsRow = target.querySelector('button[aria-label="Capabilities for Reports"]')?.closest('[role="row"]');
    expect(reportsRow?.textContent).toContain('Reports');
    const image = reportsRow?.querySelector('img');
    expect(image?.getAttribute('src')).toBe(url);
    expect(image?.getAttribute('alt')).toBe('');
    expect(image?.closest('[aria-hidden="true"]')).not.toBeNull();

    const calendarRow = target.querySelector('button[aria-label="Capabilities for Shared Calendar"]')?.closest('[role="row"]');
    expect(calendarRow?.textContent).toContain('Shared Calendar');
    expect(calendarRow?.querySelector('[aria-hidden="true"]')?.textContent?.trim()).toBe('SC');
    expect(calendarRow?.querySelector('img')).toBeNull();
    state.dispose();
  });

  it('requires an explicit capability selection after granting connector access', async (): Promise<void> => {
    const initial = initialData();
    initial.assignableTargets[0].capabilities = [
      { kind: 'tool', key: 'read', label: 'Read reports', description: '' },
      { kind: 'tool', key: 'write', label: 'Write reports', description: '' }
    ];
    const state = new GroupPermissionsState(initial, null, null);
    const target = document.createElement('div');
    document.body.append(target);
    component = mount(GroupPermissionsManager, { target, props: { state } });
    await tick();

    const disclosure = target.querySelector<HTMLButtonElement>('button[aria-label="Capabilities for Reports"]')!;
    expect(disclosure.getAttribute('aria-expanded')).toBe('false');
    expect(disclosure.textContent?.trim()).toBe('Capabilities');
    const capabilityStatus = document.getElementById(disclosure.getAttribute('aria-describedby')!)!;
    expect(capabilityStatus.textContent).toBe('Access required');
    disclosure.click();
    await tick();
    expect(disclosure.getAttribute('aria-expanded')).toBe('true');
    const details = document.getElementById(disclosure.getAttribute('aria-controls')!)!;
    expect(details.querySelector('[role="cell"][aria-colspan="3"]')).not.toBeNull();
    const [read, write] = details.querySelectorAll<HTMLInputElement>('input[type="checkbox"]');
    expect(read.disabled).toBe(true);

    const access = target.querySelector('fieldset[aria-label="Access to Reports"]')!;
    access.querySelector<HTMLInputElement>('input[value="granted"]')!.click();
    await tick();
    expect(read.disabled).toBe(false);
    expect(read.checked).toBe(false);
    expect(disclosure.textContent?.replace(/\s+/g, ' ').trim()).toBe('Capabilities 0 / 2');

    read.click();
    await tick();
    expect(disclosure.textContent?.replace(/\s+/g, ' ').trim()).toBe('Capabilities 1 / 2');

    write.click();
    await tick();
    expect(disclosure.textContent?.replace(/\s+/g, ' ').trim()).toBe('Capabilities 2');
    expect(document.getElementById(disclosure.getAttribute('aria-describedby')!)?.textContent).toBe('2 of 2 granted');

    access.querySelector<HTMLInputElement>('input[value="none"]')!.click();
    await tick();
    expect(details.hidden).toBe(true);
    expect(target.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled).toBe(true);
    state.dispose();
  });
});

describe('reactive permission catalogue integration', () => {
  it('retains staged detail through catalogue changes and clears controls when the selected group is removed', async (): Promise<void> => {
    const initial = initialData();
    const state = new GroupPermissionsState(initial, null, null);
    const target = document.createElement('div');
    document.body.append(target);
    component = mount(GroupPermissionsManager, { target, props: { state } });
    flushSync();
    const access = target.querySelector('fieldset[aria-label="Access to Reports"]')!;
    const noAccess = access.querySelector<HTMLInputElement>('input[value="none"]')!;
    const granted = access.querySelector<HTMLInputElement>('input[value="granted"]')!;
    const save = target.querySelector<HTMLButtonElement>('button[type="submit"]')!;
    const form = target.querySelector('form');
    expect(noAccess.checked).toBe(true);
    expect(granted.checked).toBe(false);
    expect(save.disabled).toBe(true);
    granted.click();
    await tick();
    const draft = state.selectedPermissionChangesJson;
    expect(draft).toContain('enabled');
    expect(draft).toContain('reports');
    expect(granted.checked).toBe(true);
    expect(save.disabled).toBe(false);
    const renamed = { ...initial.groups[0], label: 'Renamed operators', description: 'New description', revision: 2 };
    const added = { groupId: 'c', label: 'Auditors', description: 'Audit description', revision: 1 };
    state.synchronizeCatalogue([renamed, added]);
    await tick();
    expect(state.selectedPermissionChangesJson).toBe(draft);
    expect(target.querySelector('fieldset[aria-label="Access to Reports"]')).toBe(access);
    expect(granted.checked).toBe(true);
    expect(target.querySelector('button[type="submit"]')).toBe(save);
    expect(save.disabled).toBe(false);
    expect(target.querySelector('form')).toBe(form);
    state.synchronizeCatalogue([added]);
    await tick();
    expect(state.selectedGroupId).toBeNull();
    expect(state.selectedPermissionChangesJson).toBe(JSON.stringify({ connectors: [], capabilities: [] }));
    expect(target.querySelector('input[type="radio"]')).toBeNull();
    expect(target.querySelector('button[type="submit"]')).toBeNull();
    expect(target.querySelector('form')).toBeNull();
    expect(target.textContent).toContain('Select a group to edit permissions');
  });
});
