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

function openDialog(target: HTMLElement, title: string): HTMLDialogElement {
  const dialog = target.querySelector<HTMLDialogElement>('dialog[open]');
  if (!dialog) throw new Error('Missing open skill source dialog');
  const heading = document.getElementById(dialog.getAttribute('aria-labelledby') ?? '');
  expect(heading?.textContent).toBe(title);
  return dialog;
}

it('adds a second source through the modal and reopens its saved configuration for editing', async (): Promise<void> => {
  const api = new InMemorySkillSources([{ ...storedSkillSource(), name: 'Existing skills' }]);
  const state = new SkillSourcesState(api, interpretSkillSourceError, new InMemorySkillSourceSync(), interpretSkillSourceSyncError);
  const target = document.createElement('div');
  document.body.append(target);
  const screen = mount(SkillSourcesScreen, { target, props: { state } });
  try {
    await state.refreshList();
    flushSync();
    click(target, 'New skill source');
    const dialog = openDialog(target, 'New skill source');
    expect(target.querySelector('[aria-label="Skill sources"]')?.textContent).toContain('Existing skills');
    expect(dialog.querySelector('form')).toBeNull();
    expect(dialog.querySelector('[aria-current="step"]')?.textContent).toContain('Provider');
    click(dialog, 'GitHub');
    expect(dialog.querySelector('[aria-current="step"]')?.textContent).toContain('Configuration');
    click(dialog, 'Check configuration');
    await vi.waitFor(() => expect(field(dialog, 'Name').getAttribute('aria-invalid')).toBe('true'));
    fill(dialog, 'Name', '  Team skills  ');
    fill(dialog, 'Repository URL', 'https://github.com/team/skills');
    flushSync(() => field(dialog, 'GitHub App').click());
    fill(dialog, 'Connection ID', 'team_app');
    click(dialog, 'Back');
    click(dialog, 'GitHub');
    expect(field(dialog, 'Connection ID').value).toBe('team_app');
    click(dialog, 'Check configuration');
    await vi.waitFor(() => expect(dialog.querySelector('[role="status"]')?.textContent).toContain('Configuration is valid'));
    click(dialog, 'Check configuration');
    await vi.waitFor(() => expect(dialog.querySelector('[role="status"]')?.textContent).toContain('Configuration is valid'));
    await expect(api.list()).resolves.toHaveLength(1);
    click(dialog, 'Add skill source');
    await vi.waitFor(() => expect(dialog.querySelector('[role="status"]')?.textContent).toBe('Configuration saved'));
    expect(field(dialog, 'Name').value).toBe('Team skills');
    click(dialog, 'Done');
    expect(target.querySelector('dialog')).toBeNull();
    expect(target.querySelector('[aria-label="Skill sources"]')?.textContent).toContain('Existing skills');
    click(target, 'Edit Team skills');
    const editor = openDialog(target, 'Edit skill source');
    await vi.waitFor(() => expect(field(editor, 'Connection ID').value).toBe('team_app'));
    expect(document.activeElement).toBe(field(editor, 'Name'));
    expect(field(editor, 'GitHub App').checked).toBe(true);
    expect(editor.textContent).toContain('Revision 1');
    expect(editor.textContent).not.toContain('Manual sync');
    click(editor, 'Cancel');
    expect(target.querySelector('dialog')).toBeNull();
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
