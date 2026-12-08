import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import { InMemorySkillSources, storedSkillSource } from '#lib/admin/skill-sources/in-memory.test-support.js';
import { interpretSkillSourceError } from '#lib/admin/skill-sources/skill-source-state-errors.js';
import { SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
import { interpretSkillSourceSyncError } from '#lib/admin/skill-sources/skill-source-sync-errors.js';
import { InMemorySkillSourceSync, previewCandidate } from '#lib/admin/skill-sources/sync.test-support.js';
import SkillSourcesScreen from './SkillSourcesScreen.svelte';

function click(target: HTMLElement, label: string): void {
  const button = [...target.querySelectorAll('button')].find((item) => (item.getAttribute('aria-label') ?? item.textContent?.trim()) === label);
  if (!button) throw new Error(`Missing button: ${label}`);
  flushSync(() => button.click());
}

function field(target: HTMLElement, name: string): HTMLInputElement {
  const label = [...target.querySelectorAll('label')].find((item) => item.textContent?.trim() === name);
  const input = label?.control;
  if (!(input instanceof HTMLInputElement)) throw new Error(`Missing input: ${name}`);
  return input;
}

function fill(target: HTMLElement, name: string, value: string): void {
  const input = field(target, name);
  input.value = value;
  flushSync(() => input.dispatchEvent(new Event('input', { bubbles: true })));
}

it('saves GitHub App access through the form and reopens the returned source from the list', async (): Promise<void> => {
  const api = new InMemorySkillSources();
  const state = new SkillSourcesState(api, interpretSkillSourceError, new InMemorySkillSourceSync(), interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const screen = mount(SkillSourcesScreen, { target, props: { state } });
  try {
    await state.refreshList();
    flushSync();
    click(target, 'New skill source');
    fill(target, 'Name', '  Team skills  ');
    fill(target, 'Repository URL', 'https://github.com/team/skills');
    flushSync(() => field(target, 'GitHub App').click());
    fill(target, 'Connection ID', 'team_app');
    click(target, 'Save configuration');
    await vi.waitFor(() => expect(target.querySelector('[role="status"]')?.textContent).toBe('Configuration saved'));
    expect(field(target, 'Name').value).toBe('Team skills');
    expect(target.textContent).toContain('Revision 1');
    click(target, 'Back to sources');
    click(target, 'Edit Team skills');
    await vi.waitFor(() => expect(field(target, 'Connection ID').value).toBe('team_app'));
    expect(field(target, 'GitHub App').checked).toBe(true);
    expect(target.textContent).not.toContain('Manual sync');
  } finally {
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});

it('gates an empty preview behind explicit removal and retains the saved editor when publishing', async (): Promise<void> => {
  const source = { ...storedSkillSource(), configuration_version: 2 };
  const api = new InMemorySkillSources([source]);
  const sync = new InMemorySkillSourceSync();
  sync.status = {
    configuration_version: 2,
    published: { kind: 'published', configuration_version: 1, publication_version: 1, commit_id: 'old-commit', skill_count: 1 }
  };
  sync.candidate = {
    ...previewCandidate, configuration_version: 2, publication_version: 1, skill_count: 0,
    diff: { added: [], changed: [], removed: ['obsolete-skill'] }
  };
  const publish = vi.spyOn(sync, 'publish');
  const state = new SkillSourcesState(api, interpretSkillSourceError, sync, interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const screen = mount(SkillSourcesScreen, { target, props: { state } });
  try {
    await state.refreshList();
    flushSync();
    click(target, 'Edit Team skills');
    await vi.waitFor(() => expect(target.textContent).toContain('from a previous configuration revision'));
    click(target, 'Preview sync');
    await vi.waitFor(() => expect(target.textContent).toContain('No skills were found in this source.'));
    expect(target.textContent).toContain(previewCandidate.commit_id);
    expect(target.querySelector('time')?.dateTime).toBe('2026-07-14T12:34:56.000Z');
    expect(target.textContent).toContain('Added (0)');
    expect(target.textContent).toContain('Changed (0)');
    expect(target.textContent).toContain('Removed (1)');
    expect(target.textContent).toContain('obsolete-skill');
    expect(target.textContent).toContain('will remove all previously published skills');
    expect(target.textContent).not.toContain('Publish snapshot');
    expect(publish).not.toHaveBeenCalled();

    fill(target, 'Git ref', 'other');
    expect(target.textContent).not.toContain('Manual sync');
    fill(target, 'Git ref', 'main');
    await vi.waitFor(() => expect(target.textContent).toContain('from a previous configuration revision'));
    expect(target.textContent).not.toContain('obsolete-skill');

    click(target, 'Preview sync');
    await vi.waitFor(() => expect(target.textContent).toContain('Publish and remove all skills'));
    click(target, 'Publish and remove all skills');
    await vi.waitFor(() => expect(target.textContent).toContain('Published snapshot · Revision 2 · 0 skills'));
    expect(publish).toHaveBeenCalledExactlyOnceWith(source.id, previewCandidate.candidate_id);
    expect(field(target, 'Name').value).toBe(source.name);
    expect(target.textContent).not.toContain('Preview · Revision');
  } finally {
    state.dispose();
    await unmount(screen);
    target.remove();
  }
});
