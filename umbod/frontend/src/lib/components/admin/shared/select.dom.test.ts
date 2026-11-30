import { afterEach, expect, test, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import SelectTestHarness from './SelectTestHarness.test-support.svelte';
import { SelectTestModel } from './select.test-support.svelte';

let component: ReturnType<typeof mount> | undefined;

afterEach(async (): Promise<void> => {
  if (component) await unmount(component);
  component = undefined;
  document.body.replaceChildren();
  vi.restoreAllMocks();
});

async function setup(mode: 'search' | 'button' | 'freeText' = 'search'): Promise<SelectTestModel> {
  const model = new SelectTestModel();
  const target = document.createElement('div');
  document.body.append(target);
  component = mount(SelectTestHarness, { target, props: { model, mode } });
  await tick();
  return model;
}

function trigger(): HTMLInputElement | HTMLButtonElement | HTMLTextAreaElement {
  return document.querySelector<HTMLInputElement | HTMLButtonElement | HTMLTextAreaElement>('#test-choice')!;
}

async function key(key: string, init?: KeyboardEventInit): Promise<KeyboardEvent> {
  const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init });
  trigger().dispatchEvent(event);
  await tick();
  return event;
}

async function input(value: string): Promise<void> {
  trigger().value = value;
  trigger().dispatchEvent(new Event('input', { bubbles: true }));
  await tick();
}

function options(): HTMLElement[] {
  return Array.from(document.querySelectorAll('[role="option"]'));
}

test('search opens filtered current options, empty status and new results without native selects', async (): Promise<void> => {
  const model = await setup();
  expect(document.querySelector('select')).toBeNull();
  trigger().focus();
  await tick();
  expect(document.querySelector('dialog > [role="listbox"]')).not.toBeNull();
  await input('empty');
  expect(options()).toHaveLength(0);
  expect(document.querySelector('[role="status"]')?.textContent).toBe('Nothing matches');
  await input('team');
  expect(options().map((option) => option.textContent)).toEqual(['Result team']);
  const pointer = new PointerEvent('pointerdown', { bubbles: true, cancelable: true });
  options()[0].dispatchEvent(pointer);
  expect(pointer.defaultPrevented).toBe(true);
  options()[0].click();
  await tick();
  expect(model.selections).toEqual(['filtered value']);
  expect((trigger() as HTMLInputElement).value).toBe('');
  expect(document.activeElement).toBe(trigger());
  expect(trigger().getAttribute('aria-expanded')).toBe('false');
});

test('button mode opens at the first choice, uses encoded IDs, skips disabled choices and follows controlled updates', async (): Promise<void> => {
  const model = await setup('button');
  await key('ArrowDown');
  expect(trigger().getAttribute('aria-activedescendant')).toBe('test-choice-option-%20first%20value%20');
  await key('ArrowDown');
  expect(trigger().getAttribute('aria-activedescendant')).toBe('test-choice-option-second');
  model.replace([{ value: 'replacement', label: 'Replacement' }], 'replacement');
  await tick();
  expect(trigger().textContent).toContain('Replacement');
  expect(trigger().getAttribute('aria-activedescendant')).toBe('test-choice-option-replacement');
  const enter = await key('Enter');
  expect(enter.defaultPrevented).toBe(true);
  expect(model.selections).toEqual(['replacement']);
  expect(document.querySelector('input[name="choice"]')?.getAttribute('value')).toBe('replacement');
});

test('search editing keys remain native, arrows select and Enter never submits', async (): Promise<void> => {
  const model = await setup();
  expect((await key(' ')).defaultPrevented).toBe(false);
  expect((await key('Home')).defaultPrevented).toBe(false);
  expect((await key('End')).defaultPrevented).toBe(false);
  await key('ArrowDown');
  expect(trigger().getAttribute('aria-activedescendant')).toBe('test-choice-option-%20first%20value%20');
  expect((await key('Enter')).defaultPrevented).toBe(true);
  expect(model.selections).toEqual([' first value ']);
});

test('Escape consumes only the popup dismissal and Tab, blur and outside dismiss', async (): Promise<void> => {
  await setup();
  const bubbled = vi.fn();
  document.querySelector('dialog')!.addEventListener('keydown', bubbled);
  await key('ArrowDown');
  bubbled.mockClear();
  expect((await key('Escape')).defaultPrevented).toBe(true);
  expect(bubbled).not.toHaveBeenCalled();
  expect(document.querySelector('dialog form')).not.toBeNull();
  expect((await key('Escape')).defaultPrevented).toBe(false);
  expect(bubbled).toHaveBeenCalledOnce();
  await key('ArrowDown');
  expect((await key('Tab')).defaultPrevented).toBe(false);
  expect(document.querySelector('[role="listbox"]')).toBeNull();
  trigger().click();
  await tick();
  document.querySelector('form > button')!.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
  await tick();
  expect(document.querySelector('[role="listbox"]')).toBeNull();
  trigger().focus();
  await tick();
  trigger().blur();
  await tick();
  expect(document.querySelector('[role="listbox"]')).toBeNull();
});

test.each([false, true])('portalled options cannot select after disabled changes, inherited=%s', async (inherited: boolean): Promise<void> => {
  const model = await setup();
  await key('ArrowDown');
  const stale = options()[0];
  model.disable(inherited);
  if (inherited) await tick();
  stale.click();
  await key('Enter');
  flushSync();
  expect(model.selections).toEqual([]);
  if (!inherited) {
    expect(trigger().getAttribute('aria-expanded')).toBe('false');
    expect(document.querySelector('[role="listbox"]')).toBeNull();
  }
});

test('free text preserves multiline edits and keeps Enter native without an explicit suggestion', async (): Promise<void> => {
  const model = await setup('freeText');
  const textarea = document.querySelector('textarea')!;
  expect(textarea.getAttribute('rows')).toBe('1');
  const text = '  first line\nsecond line  ';
  model.replace([{ value: text, label: text }], text);
  await tick();
  expect(textarea.value).toBe(text);
  expect(textarea.getAttribute('rows')).toBe('2');
  textarea.focus();
  await tick();
  const list = document.querySelector('[role="listbox"]');
  expect(list?.getAttribute('aria-label')).toBe('choices');
  expect(list?.querySelector('[role="presentation"]')?.textContent).toBe('choices');
  expect(textarea.getAttribute('aria-controls')).toBe(list?.id);
  expect(options()[0].querySelector('span')?.textContent).toBe(text);
  expect(list?.querySelector('[role="status"]')?.textContent).toBe('Refine for more choices');
  options()[0].dispatchEvent(new MouseEvent('mousemove', { bubbles: true }));
  expect(textarea.hasAttribute('aria-activedescendant')).toBe(false);
  expect((await key('Enter')).defaultPrevented).toBe(false);
  const changedText = `${text}\n`;
  await input(changedText);
  expect(textarea.value).toBe(changedText);
  expect(model.value).toBe(changedText);
  expect(model.selections).toEqual([changedText]);
  expect(document.querySelector<HTMLInputElement>('input[name="choice"]')?.value).toBe(changedText);
  expect(model.suggestionsEvents).toEqual(['open', `input:${changedText}`]);
  await key('Escape');
  expect((await key('ArrowDown')).defaultPrevented).toBe(false);
  expect((await key('ArrowDown', { altKey: true })).defaultPrevented).toBe(true);
  expect(model.suggestionsEvents).toEqual(['open', `input:${changedText}`, 'close', 'open']);
});

test('keeps multiline caret and selection shortcuts when suggestions are empty or not explicitly active', async (): Promise<void> => {
  const model = await setup('freeText');
  const text = 'first line\nsecond line';
  model.replace([], text);
  await tick();
  trigger().focus();
  await tick();
  expect(document.querySelector('[role="listbox"]')).not.toBeNull();
  expect((await key('ArrowDown')).defaultPrevented).toBe(false);
  expect((await key('ArrowUp', { shiftKey: true })).defaultPrevented).toBe(false);
  model.replace([{ value: 'suggested', label: 'Suggested' }], text);
  await tick();
  expect((await key('ArrowDown')).defaultPrevented).toBe(false);
  expect((await key('ArrowDown', { altKey: true })).defaultPrevented).toBe(true);
  expect(trigger().getAttribute('aria-activedescendant')).toBe('test-choice-option-suggested');
  expect((await key('ArrowUp', { shiftKey: true })).defaultPrevented).toBe(false);
  expect((await key('Enter')).defaultPrevented).toBe(true);
  expect(model.selections).toEqual(['suggested']);
});

test('preserves original CRLF and CR separators when the textarea edits other text', async (): Promise<void> => {
  const model = await setup('freeText');
  const text = 'start\r\nMiddle\rEnd';
  model.replace([{ value: text, label: text }], 'existing');
  await tick();
  trigger().focus();
  await tick();
  options()[0].click();
  await tick();
  expect(model.value).toBe(text);
  expect(trigger().value).toBe('start\nMiddle\nEnd');
  await input('start\nEdited\nEnd');
  await input('start\nEdited\nEnd!');
  expect(model.value).toBe('start\r\nEdited\rEnd!');
  expect(model.suggestionsEvents.at(-1)).toBe('input:start\r\nEdited\rEnd!');
});

test('free text selects a keyboard-highlighted suggestion but leaves Shift+Enter and composition alone', async (): Promise<void> => {
  const model = await setup('freeText');
  trigger().focus();
  await tick();
  expect((await key('ArrowDown', { isComposing: true })).defaultPrevented).toBe(false);
  expect(trigger().hasAttribute('aria-activedescendant')).toBe(false);
  expect((await key('ArrowDown')).defaultPrevented).toBe(true);
  await key('ArrowDown');
  expect(trigger().getAttribute('aria-activedescendant')).toBe('test-choice-option-second');
  expect((await key('Enter', { shiftKey: true })).defaultPrevented).toBe(false);
  expect((await key('Enter', { isComposing: true })).defaultPrevented).toBe(false);
  expect(model.selections).toEqual([]);
  expect((await key('Enter')).defaultPrevented).toBe(true);
  expect(model.selections).toEqual(['second']);
  expect(model.suggestionsEvents).toEqual(['open', 'close']);
  expect(trigger().value).toBe('second');
  expect(document.activeElement).toBe(trigger());
  expect(document.querySelector('[role="listbox"]')).toBeNull();
  expect(trigger().hasAttribute('aria-activedescendant')).toBe(false);
});

test('free text reopens a full list by chevron and dismisses exactly once per interaction', async (): Promise<void> => {
  const model = await setup('freeText');
  const chevron = document.querySelector<HTMLButtonElement>('button[aria-label="Show choices"]')!;
  expect(chevron.tabIndex).toBe(-1);
  chevron.click();
  await tick();
  expect(document.activeElement).toBe(trigger());
  expect(chevron.getAttribute('aria-expanded')).toBe('true');
  chevron.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true }));
  chevron.click();
  await tick();
  expect(chevron.getAttribute('aria-expanded')).toBe('false');
  expect(model.suggestionsEvents).toEqual(['open', 'close']);
  trigger().click();
  await tick();
  expect((await key('Escape')).defaultPrevented).toBe(true);
  expect((await key('ArrowUp')).defaultPrevented).toBe(false);
  expect(model.suggestionsEvents).toEqual(['open', 'close', 'open', 'close']);
  await input('empty');
  expect(document.querySelector('[role="listbox"] .empty [role="status"]')?.textContent).toBe('Nothing matches');
  expect(model.suggestionsEvents).toEqual(['open', 'close', 'open', 'close', 'input:empty']);
  const outside = document.querySelector<HTMLButtonElement>('form > button')!;
  outside.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
  outside.focus();
  await tick();
  expect(model.suggestionsEvents).toEqual(['open', 'close', 'open', 'close', 'input:empty', 'close']);
  chevron.click();
  await tick();
  trigger().blur();
  await tick();
  expect(model.suggestionsEvents).toEqual(['open', 'close', 'open', 'close', 'input:empty', 'close', 'open', 'close']);
  expect(document.querySelector('[role="listbox"]')).toBeNull();
});

test('free text pointer selection keeps the exact suggestion value and never invokes search', async (): Promise<void> => {
  const model = await setup('freeText');
  const text = '  choice\n with spaces  ';
  model.replace([{ value: text, label: text }], 'arbitrary text');
  trigger().focus();
  await tick();
  const pointer = new PointerEvent('pointerdown', { bubbles: true, cancelable: true });
  options()[0].dispatchEvent(pointer);
  expect(pointer.defaultPrevented).toBe(true);
  options()[0].click();
  await tick();
  expect(model.selections).toEqual([text]);
  expect(trigger().value).toBe(text);
  expect(model.suggestionsEvents).toEqual(['open', 'close']);
});

test('disabled free text blocks both the editor and suggestions trigger', async (): Promise<void> => {
  const model = await setup('freeText');
  model.disable();
  await tick();
  const chevron = document.querySelector<HTMLButtonElement>('button[aria-label="Show choices"]')!;
  expect(trigger().disabled).toBe(true);
  expect(chevron.disabled).toBe(true);
  chevron.click();
  await key('ArrowDown');
  await input('ignored');
  expect(model.suggestionsEvents).toEqual([]);
  expect(model.selections).toEqual([]);
  expect(document.querySelector('[role="listbox"]')).toBeNull();
});

test('remeasures above-trigger geometry when filtered popup height changes', async (): Promise<void> => {
  vi.spyOn(window, 'innerHeight', 'get').mockReturnValue(720);
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({ left: 100, right: 300, top: 650, bottom: 694, width: 200, height: 44, x: 100, y: 650, toJSON: (): object => ({}) });
  vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement): number {
    return this.querySelectorAll('[role="option"]').length * 36;
  });
  const model = await setup();
  await key('ArrowDown');
  await vi.waitFor(() => expect((document.querySelector('[role="listbox"]') as HTMLElement).style.top).toBe('538px'));
  await input('narrow');
  await vi.waitFor(() => expect((document.querySelector('[role="listbox"]') as HTMLElement).style.top).toBe('610px'));
  model.replace([{ value: 'one', label: 'One' }, { value: 'two', label: 'Two' }, { value: 'three', label: 'Three' }], '');
  await tick();
  await vi.waitFor(() => expect((document.querySelector('[role="listbox"]') as HTMLElement).style.top).toBe('538px'));
  expect((document.querySelector('[role="listbox"]') as HTMLElement).style.maxHeight).toBe('108px');
});

test('removed or newly disabled choices cannot be selected by stale popup events', async (): Promise<void> => {
  const model = await setup();
  await key('ArrowDown');
  const stale = options()[0];
  model.replace([{ value: ' first value ', label: 'No longer enabled', disabled: true }], '');
  stale.click();
  await key('Enter');
  expect(model.selections).toEqual([]);
});
