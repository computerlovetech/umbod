import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { GroupSkillGrants } from '#lib/admin/skill-grants/port.js';
import SkillGrantsView from './SkillGrantsView.svelte';
import { SkillGrantsState } from './skill-grants-state.svelte.js';

it('renders plain metadata and distinct saved statuses for same-name skills, with no editing controls', async (): Promise<void> => {
  const source1 = '28e5381a-5e82-4caa-a404-67139d683335';
  const source2 = '70cb85e9-b187-4a1f-9014-3c0e67c04bd1';
  const grants = vi.fn<GroupSkillGrants['listForGroup']>().mockResolvedValue({
    group_id: 'a',
    items: [
      { source_id: source1, source_label: 'Team skills', name: 'review', description: '<b>Review code.</b>', granted: true },
      { source_id: source2, source_label: 'Team skills', name: 'review', description: 'Review proposals.', granted: false }
    ]
  });
  const state = new SkillGrantsState({ listForGroup: grants });
  const target = document.createElement('div');
  const view = mount(SkillGrantsView, { target, props: { state, groupId: 'a' } });
  try {
    state.show('a');
    await vi.waitFor(() => {
      flushSync();
      expect(target.querySelectorAll('li')).toHaveLength(2);
    });
    const [assigned, unassigned] = [...target.querySelectorAll('li')];
    expect(assigned?.textContent).toContain(source1);
    expect(assigned?.textContent).toContain('Stored grant');
    expect(assigned?.textContent).toContain('<b>Review code.</b>');
    expect(assigned?.querySelector('b')).toBeNull();
    expect(unassigned?.textContent).toContain(source2);
    expect(unassigned?.textContent).toContain('No stored grant');
    expect(target.textContent).toContain('don’t deliver skills through Umbod yet');
    expect(target.querySelector('button, input, a')).toBeNull();
  } finally {
    state.hide();
    await unmount(view);
  }
});

it.each([new AuthenticationRequiredError(), new HttpError(403, 'Forbidden', null)])('does not offer retry for authorization denial', async (error): Promise<void> => {
  const grants = vi.fn<GroupSkillGrants['listForGroup']>().mockRejectedValue(error);
  const state = new SkillGrantsState({ listForGroup: grants });
  const target = document.createElement('div');
  const view = mount(SkillGrantsView, { target, props: { state, groupId: 'a' } });
  try {
    state.show('a');
    await vi.waitFor(() => {
      flushSync();
      expect(target.querySelector('[role=alert]')?.textContent).toContain('Administrator access is required');
    });
    expect(target.querySelector('button')).toBeNull();
    expect(target.textContent).not.toContain('No published skills');
  } finally {
    state.hide();
    await unmount(view);
  }
});

it('offers a retry instead of presenting a failed read as an empty catalogue', async (): Promise<void> => {
  const grants = vi.fn<GroupSkillGrants['listForGroup']>()
    .mockRejectedValueOnce(new Error('Unavailable'))
    .mockResolvedValueOnce({ group_id: 'a', items: [] });
  const state = new SkillGrantsState({ listForGroup: grants });
  const target = document.createElement('div');
  const view = mount(SkillGrantsView, { target, props: { state, groupId: 'a' } });
  try {
    state.show('a');
    await vi.waitFor(() => {
      flushSync();
      expect(target.querySelector('[role=alert]')?.textContent).toContain('Couldn’t load skills');
    });
    expect(target.textContent).not.toContain('No published skills');
    const retry = target.querySelector('button');
    if (!retry) throw new Error('Missing retry control');
    flushSync(() => retry.click());
    await vi.waitFor(() => {
      flushSync();
      expect(target.textContent).toContain('No published skills');
    });
    expect(grants).toHaveBeenCalledTimes(2);
  } finally {
    state.hide();
    await unmount(view);
  }
});
