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

function render(installerBaseUrl: string): HTMLDivElement {
  const target = document.createElement('div');
  document.body.append(target);
  const component = mount(GettingStarted, {
    target,
    props: { installerBaseUrl }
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

test('switches between the browser guide and desktop setup without losing desktop progress', (): void => {
  const target = render('https://site.test/api/install/v1');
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
  expect(target.querySelector('a[href="https://claude.ai/plugins/new/upload"]')?.textContent).toContain('Upload in Claude');

  choose(target, 'desktop');
  expect(target.textContent).toContain('Choose your harness');
  expect(target.querySelector('[aria-label="Installer steps"]')?.textContent).toContain('Linux');
  expect(target.textContent).not.toContain('Set up in your browser');
});

test('downloads the existing Claude package from the workspace installer base', (): void => {
  const target = render('https://api.site.test/deployment/api/install/v1');
  choose(target, 'browser');

  const link = target.querySelector('a[download]');
  expect(link?.getAttribute('href')).toBe('https://api.site.test/deployment/api/install/v1/claude-code/package.zip');
  expect(link?.textContent).toContain('Download ZIP');
  expect(target.textContent).toContain('Umbod Claude plugin');
});
