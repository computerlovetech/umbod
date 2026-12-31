import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('#lib/components/feedback/index.js', () => ({ useToast: (): object => ({}) }));
import { flushSync, mount, tick, unmount } from 'svelte';
import GroupPermissionsManager from './GroupPermissionsManager.svelte';
import type { GroupPermissionSet } from '#lib/admin/group-permissions.js';
import { GroupPermissionsState } from './group-permissions-state.svelte';
import { connectorDefaults, InMemoryGroupPermissionsLoader, recipient, loadedGroupEditor, type GroupEditorData } from './group-editor.test-support';
import type { GroupTargetGrants } from '#lib/admin/permission-targets.js';

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
});

function initialData(): GroupEditorData {
  return {
    snapshot: { groupId: 'a', groupInstance: 'instance-a', connectorIds: [], capabilities: [] },
    assignableTargets: [{ ...connectorDefaults, id: 'reports', displayName: 'Reports', capabilities: [] }]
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
    const canonical: GroupPermissionSet = {
      ...saved,
      connectorIds: ['reports', 'other'],
      capabilities: saved.capabilities.filter((capability) => capability.connectorId !== 'retired')
    };
    const groups = new Map([['a', { ...saved, groupInstance: 'instance-a' }]]);
    const loader = new InMemoryGroupPermissionsLoader(groups, initial.assignableTargets, [
      { id: 'retired', displayName: 'Retired search', publicationStatus: 'unpublished' }
    ]);
    const save = vi.fn<GroupTargetGrants['patchGroupConnectors']>(() => {
      if (outcome === 'failure') return Promise.reject(new Error('Unavailable'));
      groups.set('a', { ...canonical, groupInstance: 'instance-a' });
      return Promise.resolve();
    });
    const state = new GroupPermissionsState(recipient(), loader, { patchGroupConnectors: save });
    await vi.waitFor(() => expect(state.editorStatus).toBe('ready'));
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
    expect(save).toHaveBeenCalledWith(recipient(), { operation: 'patch_connectors',
      connectors: [{ connector_id: 'retired', permission_status: 'disabled' }],
      capabilities: [
        { connector_id: 'retired', capability_kind: 'prompt', capability_key: 'summarize', permission_status: 'disabled' },
        { connector_id: 'retired', capability_kind: 'tool', capability_key: 'search', permission_status: 'disabled' }
      ]
    });
    expect([...state.selectedConnectorIds]).toEqual(canonical.connectorIds);
    for (const grant of canonical.capabilities) expect(state.capabilityIsGranted(grant)).toBe(true);
    expect(target.querySelector('button[aria-label="Remove saved grants for Retired search"]')).toBeNull();
    if (outcome === 'success') {
      expect(target.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled).toBe(true);
      expect(state.hasUnsavedChanges).toBe(false);
      expect(groups.get('a')).toMatchObject(canonical);
    } else {
      expect(target.querySelector('[role="status"]')?.getAttribute('aria-label')).toContain('Permissions could not be saved');
      expect(submit.disabled).toBe(false);
      expect(state.hasUnsavedChanges).toBe(true);
      expect(groups.get('a')).toMatchObject(saved);
    }
    state.dispose();
  });
});

describe('inline connector access', () => {
  it('provides a separate access switch and disclosure per connector', async (): Promise<void> => {
    const initial = initialData();
    initial.assignableTargets.push({ ...connectorDefaults, id: 'calendar', displayName: 'Shared Calendar', capabilities: [] });
    const state = await loadedGroupEditor(initial);
    component = mount(GroupPermissionsManager, { target: document.body, props: { state } });
    flushSync();

    const list = document.querySelector('ul[aria-label="Connectors"]')!;
    expect(Array.from(list.previousElementSibling!.children, (heading) => heading.textContent)).toEqual([
      'Connector', 'Capabilities', 'Access'
    ]);
    for (const name of ['Reports', 'Shared Calendar']) {
      const row = list.querySelector(`input[aria-label="Access to ${name}"]`)?.closest('li');
      const trigger = row?.querySelector(`button[aria-label="Capabilities for ${name}"]`);
      expect(trigger?.textContent).toContain(name);
      expect(trigger?.getAttribute('aria-expanded')).toBe('false');
    }
    state.dispose();
  });

  it('shows decorative icons and falls back to initials without changing connector names', async (): Promise<void> => {
    const initial = initialData();
    const url = 'https://example.com/reports.svg';
    initial.assignableTargets[0].iconUrl = url;
    initial.assignableTargets.push({ ...connectorDefaults, id: 'calendar', displayName: 'Shared Calendar', capabilities: [] });
    const state = await loadedGroupEditor(initial);
    const target = document.createElement('div');
    document.body.append(target);
    component = mount(GroupPermissionsManager, { target, props: { state } });
    flushSync();

    const reportsRow = target.querySelector('button[aria-label="Capabilities for Reports"]')?.closest('li');
    expect(reportsRow?.textContent).toContain('Reports');
    const image = reportsRow?.querySelector('img');
    expect(image?.getAttribute('src')).toBe(url);
    expect(image?.getAttribute('alt')).toBe('');
    expect(image?.closest('[aria-hidden="true"]')).not.toBeNull();

    const calendarRow = target.querySelector('button[aria-label="Capabilities for Shared Calendar"]')?.closest('li');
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
    const state = await loadedGroupEditor(initial);
    const target = document.createElement('div');
    document.body.append(target);
    component = mount(GroupPermissionsManager, { target, props: { state } });
    await tick();

    const disclosure = target.querySelector<HTMLButtonElement>('button[aria-label="Capabilities for Reports"]')!;
    expect(disclosure.getAttribute('aria-expanded')).toBe('false');
    disclosure.click();
    await tick();
    expect(disclosure.getAttribute('aria-expanded')).toBe('true');
    const details = document.getElementById(disclosure.getAttribute('aria-controls')!)!;
    expect(details.textContent).toContain('Grant connector access');
    expect(details.textContent).not.toContain('Tool exposure');
    expect(details.querySelector('input[type="radio"]')).toBeNull();
    const access = target.querySelector<HTMLInputElement>('input[aria-label="Access to Reports"]')!;
    access.click();
    await tick();
    const read = details.querySelector<HTMLInputElement>('input[aria-label="Read reports permission"]')!;
    const write = details.querySelector<HTMLInputElement>('input[aria-label="Write reports permission"]')!;
    expect(read.checked).toBe(false);
    expect(disclosure.closest('li')?.textContent).toContain('0/2 granted');
    read.click();
    await tick();
    expect(disclosure.closest('li')?.textContent).toContain('1/2 granted');
    write.click();
    await tick();
    expect(disclosure.closest('li')?.textContent).toContain('2/2 granted');
    access.click();
    await tick();
    expect(details.hidden).toBe(true);
    expect(target.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled).toBe(true);
    state.dispose();
  });
});
