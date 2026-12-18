import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { GroupSkillGrants } from '#lib/admin/skill-grants/port.js';
import { InMemorySkillGrants } from '#lib/admin/skill-grants/in-memory-skill-grants.test-support.js';
import { InMemorySkillSources, storedSkillSource } from '#lib/admin/skill-sources/in-memory.test-support.js';
import SkillGrantsView from './SkillGrantsView.svelte';
import { SkillGrantsState } from './skill-grants-state.svelte.js';

it('discloses only the selected source’s skills and stored grant statuses', async (): Promise<void> => {
  const source1 = '28e5381a-5e82-4caa-a404-67139d683335';
  const source2 = '70cb85e9-b187-4a1f-9014-3c0e67c04bd1';
  const grants = vi.fn<GroupSkillGrants['listForGroup']>().mockResolvedValue({
    group_id: 'a', groupInstance: null,
    items: [
      { source_id: source1, source_label: 'Team skills', name: 'review', description: '<b>Review code.</b>', granted: true },
      { source_id: source2, source_label: 'Team  skills', name: 'review', description: 'Review proposals.', granted: false },
      { source_id: source1, source_label: 'Team skills', name: 'triage', description: 'Triage issues.', granted: false }
    ]
  });
  const change = vi.fn<GroupSkillGrants['change']>();
  const configured = storedSkillSource();
  const state = new SkillGrantsState({ listForGroup: grants, change }, new InMemorySkillSources([
    { type: 'unsupported', provider: 'future', id: source2, configuration_version: 1, name: configured.name },
    { ...configured, id: source1, configuration_version: 4 }
  ]));
  const target = document.createElement('div');
  const view = mount(SkillGrantsView, { target, props: { state, groupId: 'a' } });
  try {
    state.show('a');
    await vi.waitFor(() => {
      flushSync();
      const rows = target.querySelectorAll('li');
      expect(rows).toHaveLength(2);
      expect(rows[0]?.textContent).toContain(configured.config.repository_url);
      expect(rows[0]?.textContent).toContain('GitHub · Revision 4');
      expect(rows[1]?.textContent).not.toContain('Revision');
      expect(rows[1]?.textContent).not.toContain(configured.config.repository_url);
      expect(rows[1]?.textContent).toContain(source2);
    });
    const first = target.querySelector<HTMLButtonElement>(`button[aria-label="Skills for Team skills (${source1})"]`);
    const second = target.querySelector<HTMLButtonElement>(`button[aria-label="Skills for Team skills (${source2})"]`);
    if (!first || !second) throw new Error('Missing source disclosure');
    expect(first.getAttribute('aria-expanded')).toBe('false');
    expect(second.getAttribute('aria-expanded')).toBe('false');
    expect(target.textContent).toContain('1 / 2 stored grants');
    expect(target.textContent).toContain('0 / 1 stored grants');
    expect(target.textContent).not.toContain('Review code.');

    flushSync(() => first.click());
    const panelId = first.getAttribute('aria-controls');
    const panel = target.querySelector<HTMLElement>(`[id="${panelId}"]`);
    expect(first.getAttribute('aria-expanded')).toBe('true');
    expect(panel?.hidden).toBe(false);
    const rows = [...(panel?.querySelectorAll('li') ?? [])];
    const review = rows.find((row) => row.querySelector('code')?.textContent === 'review');
    const triage = rows.find((row) => row.querySelector('code')?.textContent === 'triage');
    expect(review?.textContent).toContain('Stored grant');
    expect(triage?.textContent).toContain('No stored grant');
    expect(panel?.querySelector('button')).toBeNull();
    expect(change).not.toHaveBeenCalled();
    expect(panel?.textContent).toContain('<b>Review code.</b>');
    expect(panel?.querySelector('b')).toBeNull();
    expect(target.textContent).not.toContain('Review proposals.');

    flushSync(() => second.click());
    expect(first.getAttribute('aria-expanded')).toBe('false');
    expect(panel?.hidden).toBe(true);
    expect(second.getAttribute('aria-expanded')).toBe('true');
    expect(target.textContent).toContain('Review proposals.');
    expect(target.textContent).not.toContain('Review code.');
    const secondPanel = target.querySelector(`[id="${second.getAttribute('aria-controls')}"]`);
    expect(secondPanel?.textContent).not.toContain('Stored grant');
    expect(secondPanel?.textContent).toContain('No stored grant');
    flushSync(() => second.click());
    expect(second.getAttribute('aria-expanded')).toBe('false');
    expect(target.textContent).not.toContain('Review proposals.');
    expect(target.textContent).toContain('A grant does not confirm runtime access.');
    expect(target.textContent).toContain('Stored grants are read-only');
    expect(target.querySelectorAll('button')).toHaveLength(2);
    expect(target.querySelector('input, form')).toBeNull();
    expect(grants).toHaveBeenCalledTimes(1);
  } finally {
    state.hide();
    await unmount(view);
  }
});

it('sends staged grants and revocations only on save even when source configuration is unavailable', async (): Promise<void> => {
  const grants = new InMemorySkillGrants([{
    group_id: 'a', groupInstance: 'instance-a',
    items: [{ source_id: '28e5381a-5e82-4caa-a404-67139d683335', source_label: 'Team skills', name: 'review', description: 'Review code.', granted: false }]
  }]);
  const change = vi.spyOn(grants, 'change');
  const state = new SkillGrantsState(grants, { list: vi.fn<InMemorySkillSources['list']>().mockRejectedValue(new Error('Unavailable')) });
  const target = document.createElement('div');
  document.body.append(target);
  const view = mount(SkillGrantsView, { target, props: { state, groupId: 'a' } });
  try {
    state.show('a');
    await vi.waitFor(() => { flushSync(); expect(target.textContent).toContain('0 / 1 stored grants'); });
    const disclosure = target.querySelector<HTMLButtonElement>('button[aria-label="Skills for Team skills"]');
    if (!disclosure) throw new Error('Missing source disclosure');
    flushSync(() => disclosure.click());
    const toggle = target.querySelector<HTMLInputElement>('input[type="checkbox"][aria-label="Stored grant for review from Team skills"]');
    const save = target.querySelector<HTMLButtonElement>('button[type="submit"]');
    if (!toggle || !save) throw new Error('Missing permission controls');
    expect(toggle.checked).toBe(false);
    expect(save.disabled).toBe(true);
    flushSync(() => toggle.click());
    expect(toggle.disabled).toBe(false);
    expect(toggle.checked).toBe(true);
    expect(save.disabled).toBe(false);
    expect(target.querySelector('[aria-label="Unsaved changes"]')).not.toBeNull();
    expect(target.textContent).toContain('0 / 1 stored grants');
    expect(change).not.toHaveBeenCalled();
    flushSync(() => toggle.click());
    expect(save.disabled).toBe(true);
    expect(change).not.toHaveBeenCalled();
    flushSync(() => toggle.click());
    flushSync(() => save.click());
    expect(toggle.disabled).toBe(true);
    expect(save.disabled).toBe(true);
    await vi.waitFor(() => {
      flushSync();
      expect(toggle.disabled).toBe(false);
      expect(toggle.checked).toBe(true);
      expect(target.textContent).toContain('1 / 1 stored grants');
    });
    expect(save.disabled).toBe(true);
    expect(change).toHaveBeenCalledTimes(1);
    flushSync(() => toggle.click());
    expect(toggle.checked).toBe(false);
    expect(change).toHaveBeenCalledTimes(1);
    flushSync(() => save.click());
    await vi.waitFor(() => {
      flushSync();
      expect(toggle.disabled).toBe(false);
      expect(toggle.checked).toBe(false);
      expect(target.textContent).toContain('0 / 1 stored grants');
    });
    expect(save.disabled).toBe(true);
    expect(change).toHaveBeenCalledTimes(2);
  } finally {
    state.hide();
    await unmount(view);
    target.remove();
  }
});

it.each([new AuthenticationRequiredError(), new HttpError(403, 'Forbidden', null)])('does not offer retry for authorization denial', async (error): Promise<void> => {
  const grants = vi.fn<GroupSkillGrants['listForGroup']>().mockRejectedValue(error);
  const state = new SkillGrantsState({ listForGroup: grants, change: vi.fn<GroupSkillGrants['change']>() }, new InMemorySkillSources());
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
    .mockResolvedValueOnce({ group_id: 'a', groupInstance: null, items: [] });
  const state = new SkillGrantsState({ listForGroup: grants, change: vi.fn<GroupSkillGrants['change']>() }, new InMemorySkillSources());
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
