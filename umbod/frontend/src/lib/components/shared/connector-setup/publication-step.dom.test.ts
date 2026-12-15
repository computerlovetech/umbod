import { mount, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import PublicationStep from './PublicationStep.svelte';

let rendered: ReturnType<typeof mount>;

function show(status: 'ready' | 'publishing' | 'unknown' | 'rejected' | 'published'): HTMLButtonElement[] {
  rendered = mount(PublicationStep, {
    target: document.body,
    props: { name: '<b>Listings</b>', connectorId: 'connector-1', revisionId: 'revision-2', status, onPublish, onFinish }
  });
  return Array.from(document.querySelectorAll('button'));
}

const onPublish = vi.fn<() => void>();
const onFinish = vi.fn<() => void>();

afterEach(async (): Promise<void> => {
  await unmount(rendered);
  onPublish.mockClear();
  onFinish.mockClear();
});

test('renders reviewed identity as text and leaves both actions to the host', (): void => {
  const [publish, finish] = show('ready');
  expect(document.querySelector('b')).toBeNull();
  expect(document.body.textContent).toContain('<b>Listings</b>');
  expect(document.body.textContent).toContain('connector-1');
  expect(document.body.textContent).toContain('revision-2');
  expect(onPublish).not.toHaveBeenCalled();
  expect(publish.textContent.trim()).toBe('Publish connector');
  expect(finish.textContent.trim()).toBe('Finish without publishing');
  finish.click();
  expect(onFinish).toHaveBeenCalledTimes(1);
  expect(onPublish).not.toHaveBeenCalled();
  publish.click();
  expect(onPublish).toHaveBeenCalledTimes(1);
});

test('blocks both actions during publication', (): void => {
  const buttons = show('publishing');
  expect(buttons).toHaveLength(2);
  for (const button of buttons) {
    expect(button.disabled).toBe(true);
    button.click();
  }
  expect(onPublish).not.toHaveBeenCalled();
  expect(onFinish).not.toHaveBeenCalled();
});

test.each(['unknown', 'rejected', 'published'] as const)('only allows finishing after %s', (status): void => {
  const buttons = show(status);
  expect(buttons).toHaveLength(1);
  expect(document.querySelector(status === 'published' ? '[role="status"]' : '[role="alert"]')).not.toBeNull();
  buttons[0].click();
  expect(onFinish).toHaveBeenCalledTimes(1);
  expect(onPublish).not.toHaveBeenCalled();
});
