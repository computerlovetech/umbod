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
    props: { installerBaseUrl, mcpEndpointUrl: 'https://mcp.site.test/team/mcp' }
  });
  cleanups.push(async (): Promise<void> => { await unmount(component); target.remove(); });
  flushSync();
  return target;
}

function choose(target: ParentNode, path: string): void {
  const input = target.querySelector<HTMLInputElement>(`input[type="radio"][value="${path}"]`);
  if (!input) throw new Error(`Missing setup path ${path}`);
  input.click();
  flushSync();
  expect(input.checked).toBe(true);
}

function button(target: ParentNode, label: string): HTMLButtonElement {
  const match = Array.from(target.querySelectorAll('button')).find((candidate) => candidate.textContent?.trim() === label);
  if (!match) throw new Error(`Missing button ${label}`);
  return match;
}

function clickButton(target: ParentNode, label: string): void {
  button(target, label).click();
  flushSync();
}

test('preserves both wizards when switching setup paths', (): void => {
  const target = render('https://site.test/api/install/v1');
  expect(target.querySelector<HTMLInputElement>('input[value="desktop"]')?.checked).toBe(true);
  expect(target.textContent).toContain('Choose your platform');
  expect(target.textContent).not.toContain('Set up in your browser');
  choose(target, 'linux');
  clickButton(target, 'Continue');

  choose(target, 'browser');
  expect(target.querySelector('[aria-label="Installer steps"]')).toBeNull();
  expect(target.textContent).toContain('Choose your assistant');
  choose(target, 'claude');
  clickButton(target, 'Continue');

  choose(target, 'desktop');
  expect(target.textContent).toContain('Choose your harness');
  expect(target.querySelector('[aria-label="Installer steps"]')?.textContent).toContain('Linux');
  choose(target, 'browser');
  expect(target.querySelector('a[download]')?.textContent).toContain('Download Claude plugin');
});

test('requires a choice and displays only the selected browser archive and its instructions', (): void => {
  const installerBase = 'https://api.site.test/deployment/api/install/v1';
  const target = render(installerBase);
  choose(target, 'browser');

  expect(target.textContent).toContain('Step 1 of 2');
  expect(button(target, 'Continue').disabled).toBe(true);
  expect(target.querySelector<HTMLButtonElement>('[aria-label="Browser setup steps"] button:last-child')?.disabled).toBe(true);
  expect(target.querySelector('a[download]')).toBeNull();

  choose(target, 'claude');
  clickButton(target, 'Continue');
  expect(target.textContent).toContain('Step 2 of 2');
  expect(target.querySelectorAll('a[download]')).toHaveLength(1);
  expect(target.querySelector('a[download]')?.getAttribute('href')).toBe(`${installerBase}/browser/claude/plugin.zip`);
  expect(target.textContent).toContain('Upload plugin');
  expect(target.textContent).not.toContain('Connect Umbod separately');

  clickButton(target, 'Back');
  expect(target.querySelector<HTMLInputElement>('input[value="claude"]')?.checked).toBe(true);
  choose(target, 'chatgpt');
  clickButton(target, 'Continue');

  expect(target.querySelectorAll('a[download]')).toHaveLength(1);
  expect(target.querySelector('a[download]')?.getAttribute('href')).toBe(`${installerBase}/browser/chatgpt/skill.zip`);
  expect(target.textContent).toContain('Upload from your computer');
  expect(target.textContent).toContain('Connect Umbod separately');
  expect(target.querySelector('article code')?.textContent).toBe('https://mcp.site.test/team/mcp');
});
