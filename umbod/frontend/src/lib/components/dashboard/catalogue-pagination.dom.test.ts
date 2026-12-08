import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import type { CatalogueCapability } from '#lib/dashboard/domain/schemas.js';
import CatalogueCapabilities from './CatalogueCapabilities.svelte';

let component: ReturnType<typeof mount> | undefined;
let target: HTMLElement;

function show(toolCount: number): void {
  const tools = Array.from({ length: toolCount }, (_, index): CatalogueCapability => ({
    kind: 'tool', key: `tool-${index + 1}`, name: `Tool ${index + 1}`,
    description: index === toolCount - 1 ? 'Find the unique match' : 'Find a record',
    input_schema: { type: 'object' }, output_schema: { status: 'absent' }
  }));
  target = document.createElement('div');
  document.body.append(target);
  component = mount(CatalogueCapabilities, { target, props: { capabilities: [
    ...tools, { kind: 'prompt', key: 'compose', name: 'Compose a message', description: 'Draft a message' }
  ] } });
  flushSync();
}

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  target?.remove();
});

function element<T extends Element>(selector: string, root: ParentNode = target): T {
  const match = root.querySelector<T>(selector);
  if (!match) throw new Error(`Missing element: ${selector}`);
  return match;
}

function button(label: string): HTMLButtonElement {
  const match = [...target.querySelectorAll('button')].find((candidate) => candidate.textContent?.trim() === label);
  if (!match) throw new Error(`Missing button: ${label}`);
  return match;
}

function scrollRegion(): HTMLElement {
  return element('[role="region"][aria-label="Scrollable tool list"]');
}

function displayedTools(): string[] {
  return [...scrollRegion().querySelectorAll('li > article .tool-title > code')]
    .map((code) => code.textContent?.trim() ?? '');
}

function search(query: string): void {
  const input = element<HTMLInputElement>('input[type="search"]');
  input.value = query;
  flushSync((): void => { input.dispatchEvent(new Event('input', { bubbles: true })); });
}

test('places the read-only cards in a scroll region with the pager outside it', async (): Promise<void> => {
  show(21);
  expect(displayedTools()).toHaveLength(20);
  expect(displayedTools()).toContain('tool-1');
  expect(displayedTools()).not.toContain('tool-21');
  expect(target.textContent).toContain('Page 1 of 2');
  expect(target.textContent).not.toContain('Activation status');
  expect(button('Previous').disabled).toBe(true);
  expect(scrollRegion().contains(button('Next'))).toBe(false);

  button('Next').focus();
  button('Next').click();
  await tick();
  expect(displayedTools()).toEqual(['tool-21']);
  expect(element('nav[aria-label="Tool catalog pagination"] [role="status"]').textContent).toBe('Page 2 of 2');
  expect(button('Next').disabled).toBe(true);
  await vi.waitFor((): void => expect(document.activeElement).toBe(button('Previous')));

  flushSync((): void => button('Previous').click());
  expect(displayedTools()).toContain('tool-1');
});

test('searches all tools and returns to the first page when the query changes', (): void => {
  show(21);
  flushSync((): void => button('Next').click());

  search('unique match');
  expect(displayedTools()).toEqual(['tool-21']);
  expect(target.textContent).toContain('Page 1 of 1');
  expect(target.textContent).toContain('Showing 1 of 21 tools');

  search('no tool matches this');
  expect(target.textContent).toContain('No matching capabilities');
  expect(target.querySelector('[aria-label="Scrollable tool list"]')).toBeNull();

  search('');
  expect(displayedTools()).toContain('tool-1');
  expect(target.textContent).toContain('Page 1 of 2');
});

test('offers the admin page sizes and returns to page one after changing size', (): void => {
  show(51);
  flushSync((): void => button('Next').click());
  flushSync((): void => element<HTMLButtonElement>('[role="combobox"]').click());
  const listbox = element('[role="listbox"][aria-label="Tools per page"]', document.body);
  const options = [...listbox.querySelectorAll<HTMLElement>('[role="option"]')];
  expect(options.map((option) => option.querySelector('span')?.textContent)).toEqual(['20', '50', '100']);
  const fifty = options.find((option) => option.textContent?.trim() === '50');
  if (!fifty) throw new Error('Missing 50-tools option');
  flushSync((): void => fifty.click());
  expect(displayedTools()).toHaveLength(50);
  expect(displayedTools()).toContain('tool-1');
  expect(target.textContent).toContain('Page 1 of 2');
});

test('leaves prompts outside the tool pager and restarts tool browsing on return', (): void => {
  show(21);
  flushSync((): void => button('Next').click());
  const tabs = element('nav[aria-label="Connector capabilities"]');
  const promptTab = [...tabs.querySelectorAll('button')].find((tab) => tab.textContent?.includes('Prompts'));
  if (!promptTab) throw new Error('Missing Prompts tab');
  flushSync((): void => promptTab.click());
  expect(target.textContent).toContain('Compose a message');
  expect(target.textContent).not.toContain('Tools per page');
  expect(target.querySelector('[aria-label="Scrollable tool list"]')).toBeNull();

  const toolsTab = [...tabs.querySelectorAll('button')].find((tab) => tab.textContent?.includes('Tools'));
  if (!toolsTab) throw new Error('Missing Tools tab');
  flushSync((): void => toolsTab.click());
  expect(target.textContent).toContain('Page 1 of 2');
});
