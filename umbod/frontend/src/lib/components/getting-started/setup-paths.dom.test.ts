import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import GettingStarted from './GettingStarted.svelte';

vi.mock('#lib/telemetry-setup/infrastructure/api.js', async () => {
  const { InMemoryTelemetrySetup } = await import('#lib/telemetry-setup/in-memory-api.test-support.js');
  return { browserTelemetrySetupApi: (): InstanceType<typeof InMemoryTelemetrySetup> => new InMemoryTelemetrySetup() };
});

const cleanups: (() => Promise<void>)[] = [];

afterEach(async (): Promise<void> => {
  for (const cleanup of cleanups.splice(0)) await cleanup();
});

function render(browserSkillZipUrl?: string): HTMLDivElement {
  const target = document.createElement('div');
  document.body.append(target);
  const component = mount(GettingStarted, {
    target,
    props: { installerBaseUrl: 'https://site.test/api/install/v1', browserSkillZipUrl }
  });
  cleanups.push(async (): Promise<void> => { await unmount(component); target.remove(); });
  flushSync();
  return target;
}

function choose(target: ParentNode, path: 'desktop' | 'browser'): void {
  const input = target.querySelector<HTMLInputElement>(`input[type="radio"][value="${path}"]`);
  if (!input) throw new Error(`Missing setup path ${path}`);
  input.click();
  flushSync();
  expect(input.checked).toBe(true);
}

test('switches between browser guides and desktop setup without losing desktop progress', (): void => {
  const target = render();
  expect(target.querySelector<HTMLInputElement>('input[value="desktop"]')?.checked).toBe(true);
  expect(target.textContent).toContain('Choose your platform');
  expect(target.textContent).not.toContain('Set up in your browser');
  const linux = target.querySelector<HTMLInputElement>('input[value="linux"]');
  if (!linux) throw new Error('Missing Linux platform');
  linux.click();
  flushSync();
  const next = Array.from(target.querySelectorAll('button')).find((button) => button.textContent === 'Continue');
  if (!next) throw new Error('Missing Continue button');
  next.click();
  flushSync();

  choose(target, 'browser');
  expect(target.querySelector('[aria-label="Installer steps"]')).toBeNull();
  expect(target.textContent).toContain('Upload the Umbod ZIP');
  expect(target.textContent).toContain('Add → Upload from your computer');
  expect(target.querySelector('a[href="https://claude.ai/plugins/new/upload"]')?.textContent).toContain('Upload in Claude');
  expect(target.querySelector('a[href="https://help.openai.com/en/articles/20001066-skills-in-chatgpt"]')?.textContent).toContain('ChatGPT upload guide');

  choose(target, 'desktop');
  expect(target.textContent).toContain('Choose your harness');
  expect(target.querySelector('[aria-label="Installer steps"]')?.textContent).toContain('Linux');
  expect(target.textContent).not.toContain('Set up in your browser');
});

test('offers a ZIP download only when the workspace has a configured archive', (): void => {
  const archive = 'https://downloads.example.test/umbod-skill.zip';
  const configured = render(archive);
  choose(configured, 'browser');
  const link = configured.querySelector('a[download]');
  expect(link?.getAttribute('href')).toBe(archive);
  expect(link?.textContent).toContain('Download ZIP');

  const unconfigured = render();
  choose(unconfigured, 'browser');
  expect(unconfigured.querySelector('a[download]')).toBeNull();
  expect(unconfigured.textContent).toContain('No ZIP download is available for this workspace.');
});
