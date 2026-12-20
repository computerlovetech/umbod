import { flushSync, mount, unmount } from 'svelte';
import { onTestFinished, expect, type Mock, it, vi } from 'vitest';
import { afterPendingUpdates } from '#lib/after-pending-updates.test-support.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { SetupStatus } from '#lib/admin/skill-sources/domain/setup-schemas.js';
import { InMemoryGitHubAppConnections, storedGitHubAppConnection } from '#lib/admin/skill-sources/github-app-connections.test-support.js';
import { deferred } from '#lib/admin/skill-sources/in-memory.test-support.js';
import type { SkillSourceSetups } from '#lib/admin/skill-sources/setup-port.js';
import SkillSetupPage from './SkillSetupPage.svelte';

const setup_id = 'c0d0a723-7c47-4a05-b7ec-330486d7b421';
const source_id = '7c029b45-66f9-4bf1-8c8a-77c1bb5ff153';
const source = {
  type: 'github', name: 'Team skills',
  config: { repository_url: storedGitHubAppConnection.repository_url, ref: 'main', directory: '.', access: { type: 'public' } }
} as const;
const saved = { setup_id, source_id, status: 'saved', configuration_version: 3 } as const;

function pending(): Extract<SetupStatus, { status: 'waiting_for_user' }> {
  return {
    setup_id, status: 'waiting_for_user', expires_at: new Date(Date.now() + 60000).toISOString(),
    proposal: { action: 'update', source, source_id, expected_configuration_version: 2 }
  };
}

function setup(initial: SetupStatus = pending()): { [K in keyof SkillSourceSetups]: Mock<SkillSourceSetups[K]> } {
  const skillSourceSetups = {
    status: vi.fn<SkillSourceSetups['status']>().mockResolvedValue(initial),
    approve: vi.fn<SkillSourceSetups['approve']>().mockResolvedValue(saved),
    cancel: vi.fn<SkillSourceSetups['cancel']>().mockResolvedValue({ setup_id, status: 'cancelled' })
  };
  const api = { skillSourceSetups, gitHubAppConnections: new InMemoryGitHubAppConnections([storedGitHubAppConnection]) };
  const target = document.body.appendChild(document.createElement('div'));
  const page = mount(SkillSetupPage, { target, props: { id: setup_id, api } });
  onTestFinished(async (): Promise<void> => {
    vi.useRealTimers();
    await unmount(page);
    target.remove();
  });
  return skillSourceSetups;
}

function click(label: string): void {
  const button = [...document.querySelectorAll('button')].find((item) => item.getAttribute('aria-label') === label);
  if (!button) throw new Error(`Missing button: ${label}`);
  flushSync(() => button.click());
}

function choose(name: string, value: string): void {
  const control = [...document.querySelectorAll('label')].find((item) => item.textContent?.trim() === name)?.control;
  if (!control) throw new Error(`Missing selector: ${name}`);
  flushSync(() => control.click());
  const option = [...document.querySelectorAll<HTMLElement>('[role="option"]')].find((item) => item.textContent?.trim().startsWith(value));
  if (!option) throw new Error(`Missing option: ${value}`);
  flushSync(() => option.click());
}

function rendered(): Promise<string> {
  return afterPendingUpdates(() => document.body.textContent ?? '');
}

it('reviews the fixed update target and effects, then saves only the edited settings and selected connection', async (): Promise<void> => {
  const api = setup();
  const text = await rendered();
  expect(text).toContain(source_id);
  expect(text).toContain('Revision 2');
  expect(text).toContain('pending preview');
  expect(text).toContain('repository URL, Git ref or directory');
  expect(text).toContain('group grants');
  const input = document.querySelector<HTMLInputElement>('[data-skill-source-name]');
  if (!input) throw new Error('Missing source name');
  expect(input.value).toBe(source.name);
  input.value = 'Updated';
  flushSync(() => input.dispatchEvent(new Event('input', { bubbles: true })));
  choose('Access', 'GitHub App');
  await rendered();
  choose('Connection', storedGitHubAppConnection.name);
  expect(await rendered()).toContain(storedGitHubAppConnection.id);
  expect(document.querySelector('textarea, input[type=password], [data-manage-skill-source-connections]')).toBeNull();
  expect(api.approve).not.toHaveBeenCalled();
  click('Save source');
  expect(await rendered()).toContain('Skill source saved');
  expect(api.approve).toHaveBeenCalledExactlyOnceWith(setup_id, { source: {
    ...source, name: 'Updated', config: { ...source.config, access: { type: 'github_app', connection_id: storedGitHubAppConnection.id } }
  } }, expect.any(AbortSignal));
});

it('allows a proposed saved connection to be replaced with public access', async (): Promise<void> => {
  const proposed = { ...source, config: { ...source.config, access: { type: 'github_app', connection_id: storedGitHubAppConnection.id } } } as const;
  const api = setup({ ...pending(), proposal: { action: 'create', source: proposed } });
  expect(await rendered()).toContain(storedGitHubAppConnection.name);
  choose('Access', 'Public');
  click('Save source');
  await rendered();
  expect(api.approve).toHaveBeenCalledExactlyOnceWith(setup_id, { source }, expect.any(AbortSignal));
});

it('distinguishes a concurrent decision from saving the current edits', async (): Promise<void> => {
  const api = setup();
  await rendered();
  api.approve.mockRejectedValueOnce(new HttpError(409, '', { detail: { code: 'already_saved' } }));
  click('Save source');
  expect(await rendered()).toContain('Your changes were not applied');
  api.status.mockResolvedValueOnce(saved);
  click('Check status');
  expect(await rendered()).toContain(source_id);
  expect(api.approve).toHaveBeenCalledOnce();
});

it('reads back an uncertain save without repeating approval', async (): Promise<void> => {
  const api = setup();
  await rendered();
  api.approve.mockRejectedValueOnce(new HttpError(503, 'private', {}));
  api.status.mockResolvedValueOnce(saved);
  click('Save source');
  expect(await rendered()).toContain('Could not confirm');
  expect(document.body.textContent).not.toContain('private');
  expect(api.status).toHaveBeenCalledOnce();
  click('Check status');
  expect(await rendered()).toContain('Skill source saved');
  expect(api.approve).toHaveBeenCalledOnce();
});

it('blocks repeat writes during approval and keeps the editor after an access failure', async (): Promise<void> => {
  const api = setup();
  const response = deferred<SetupStatus>();
  api.approve.mockReturnValueOnce(response.promise);
  await rendered();
  click('Save source');
  expect(document.querySelector('fieldset')?.disabled).toBe(true);
  click('Save source');
  click('Cancel setup');
  response.reject(new HttpError(422, 'private', {}));
  expect(await rendered()).toContain('Configuration not saved');
  expect(document.querySelector('fieldset')?.disabled).toBe(false);
  expect(api.approve).toHaveBeenCalledOnce();
  expect(api.cancel).not.toHaveBeenCalled();
});

it('cancels without saving', async (): Promise<void> => {
  const api = setup();
  await rendered();
  click('Cancel setup');
  expect(await rendered()).toContain('Setup cancelled');
  expect(api.cancel).toHaveBeenCalledOnce();
  expect(api.approve).not.toHaveBeenCalled();
});

it('closes the editor at expiry without writing', async (): Promise<void> => {
  vi.useFakeTimers();
  const api = setup();
  await rendered();
  vi.advanceTimersByTime(60000);
  expect(await rendered()).toContain('expired');
  expect(document.querySelector('input')).toBeNull();
  expect(api.approve).not.toHaveBeenCalled();
});

it.each([[403, 'permission'], [404, 'not found'], [409, 'changed']] as const)(
  'removes controls after HTTP %s', async (status, message): Promise<void> => {
    const api = setup();
    await rendered();
    api.approve.mockRejectedValueOnce(new HttpError(status, '', {}));
    click('Save source');
    expect(await rendered()).toContain(message);
    expect(document.querySelector('input, button')).toBeNull();
  }
);
