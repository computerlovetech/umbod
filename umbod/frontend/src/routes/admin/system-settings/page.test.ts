import { render } from 'svelte/server';
import { Window } from 'happy-dom';
import { expect, test, vi } from 'vitest';
import { configuredWorkspaceSession } from '#lib/workspace/session-presentation.js';
import type { HeaderAccountIdentityState } from '#lib/header/accountIdentity.js';
import SystemSettingsPage from './+page.svelte';

vi.mock('$app/state', () => ({ page: { url: new URL('https://umbod.test/admin/system-settings') } }));
vi.mock('$app/navigation', () => ({ beforeNavigate: vi.fn() }));

const accountIdentity: HeaderAccountIdentityState = { kind: 'visible', name: 'Administrator', email: 'admin@example.test', picture: null, hiddenValues: { id: 'administrator' } };

function sections(filesystemEnabled: boolean): { links: (string | undefined)[]; detail: string | null | undefined } {
  const document = new Window().document;
  document.body.innerHTML = render(SystemSettingsPage, { props: { data: { accountIdentity, sessionPresentation: configuredWorkspaceSession, filesystemEnabled } } }).body;
  return {
    links: [...document.querySelectorAll('aside[aria-label="Settings sections"] a strong')].map((title) => title.textContent),
    detail: document.querySelector('header h2')?.textContent
  };
}

test('System settings opens on another section without a filesystem entry when the filesystem is off', (): void => {
  const { links, detail } = sections(false);
  expect(links).not.toContain('Filesystem');
  expect(links[0]).toBe('Group mappings');
  expect(detail).toBe('Group mappings');
});

test('System settings opens on Filesystem when the filesystem is on', (): void => {
  const { links, detail } = sections(true);
  expect(links[0]).toBe('Filesystem');
  expect(detail).toBe('Filesystem');
});
