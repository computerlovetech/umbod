import { mount, tick, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import type { NativePending } from '#lib/admin/native-setup/domain.js';
import type { NativeSetup } from '#lib/admin/native-setup/port.js';
import NativeSetupPage from './NativeSetupPage.svelte';
import { NativeSetupState } from './native-setup-state.svelte.js';

const id = 'a227e0c3-bcd1-4f4a-b43f-1f13738250be';
const open = vi.fn<(id: string) => void>();
let component: ReturnType<typeof mount>;

async function show(saved = true): Promise<{
  approve: ReturnType<typeof vi.fn<NativeSetup['approve']>>;
  cancel: ReturnType<typeof vi.fn<NativeSetup['cancel']>>;
}> {
  const review: NativePending = {
    status: 'waiting_for_user', setup_id: id, connector_id: 'catalog', connector_name: 'Catalog',
    expires_at: new Date(Date.now() + 60_000).toISOString(),
    fields: [
      { name: 'token', type: 'string', required: true, secret: true },
      { name: 'host', type: 'string', required: true, secret: false },
      { name: 'limit', type: 'integer', required: false, secret: false },
      { name: 'ratio', type: 'number', required: false, secret: false },
      { name: 'local', type: 'boolean', required: true, secret: false }
    ],
    settings: { host: 'initial', local: 'false' }, configuration_saved: saved
  };
  const approve = vi.fn<NativeSetup['approve']>().mockResolvedValue({ kind: 'review', review: { status: 'ready', connector_id: 'catalog' } });
  const cancel = vi.fn<NativeSetup['cancel']>().mockResolvedValue({ kind: 'review', review: { status: 'needs_attention', reason: 'cancelled' } });
  const api: NativeSetup = { get: () => Promise.resolve({ kind: 'review', review }), approve, cancel };
  component = mount(NativeSetupPage, { target: document.body, props: { state: new NativeSetupState(id, api, open) } });
  await vi.waitFor(() => expect(document.querySelector('form')).not.toBeNull());
  return { approve, cancel };
}

function input(name: string): HTMLInputElement {
  const element = document.querySelector<HTMLInputElement>(`input[name="${name}"]`);
  if (!element) throw new Error(`Missing ${name}`);
  return element;
}

async function change(name: string, value: string): Promise<void> {
  const element = input(name);
  element.value = value;
  element.dispatchEvent(new Event('input', { bubbles: true }));
  await tick();
}

async function click(label: string): Promise<void> {
  const button = Array.from(document.querySelectorAll('button')).find((item) => item.textContent.trim() === label);
  if (!button) throw new Error(`Missing ${label}`);
  button.click();
  await tick();
  await tick();
}

afterEach(async (): Promise<void> => {
  await unmount(component);
  open.mockClear();
  vi.useRealTimers();
});

test('preserves a saved secret by omission and opens the confirmed connector', async (): Promise<void> => {
  const { approve } = await show();
  expect(input('host').value).toBe('initial');
  expect(input('token').type).toBe('password');
  expect(input('token').value).toBe('');
  await click('Save settings');
  expect(approve.mock.calls[0]?.[1]).toEqual({ settings: { host: 'initial', local: 'false' } });
  expect(open).toHaveBeenCalledWith('catalog');
});

test('an unavailable check keeps public edits and requires entering a replacement again', async (): Promise<void> => {
  const { approve } = await show(false);
  approve.mockResolvedValueOnce({ kind: 'check_unavailable' });
  await change('host', 'new');
  await change('token', 'first');
  await click('Save settings');
  expect(document.body.textContent).toContain('Try again later');
  expect(input('host').value).toBe('new');
  expect(input('token').value).toBe('');
  await change('token', 'second');
  await click('Save settings');
  expect(approve).toHaveBeenCalledTimes(2);
  expect(open).toHaveBeenCalledWith('catalog');
});

test('retains edited settings after a fresh credentials challenge and accepts a replacement', async (): Promise<void> => {
  const { approve } = await show();
  approve.mockResolvedValueOnce({ kind: 'fresh_credentials_required' });
  await change('host', 'new');
  await click('Save settings');
  expect(document.body.textContent).toContain('Re-enter');
  expect(input('host').value).toBe('new');
  await change('token', 'replacement');
  await click('Save settings');
  expect(approve.mock.calls[1]?.[1]).toEqual({ settings: { host: 'new', local: 'false', token: 'replacement' } });
  expect(document.querySelector('form')).toBeNull();
});

test('requires a new secret and validates numbers before posting string values', async (): Promise<void> => {
  const { approve } = await show(false);
  await click('Save settings');
  expect(approve).not.toHaveBeenCalled();
  await change('limit', '3.2');
  await change('token', 'fresh');
  await click('Save settings');
  expect(approve).not.toHaveBeenCalled();
  await change('limit', '3');
  await change('ratio', '0.5');
  await change('token', 'fresh');
  await click('Save settings');
  expect(approve.mock.calls[0]?.[1].settings).toMatchObject({ limit: '3', ratio: '0.5', token: 'fresh' });
});

test('cancellation removes the secret without submitting settings', async (): Promise<void> => {
  const { cancel, approve } = await show();
  await change('token', 'discard');
  await click('Cancel setup');
  expect(cancel).toHaveBeenCalledWith(id, expect.anything());
  expect(approve).not.toHaveBeenCalled();
  expect(document.body.textContent).toContain('cancelled');
  expect(document.querySelector('form')).toBeNull();
});

test('places credentials last and clears typed secrets whenever a public setting changes', async (): Promise<void> => {
  const { approve } = await show();
  expect(Array.from(document.querySelectorAll('input')).at(-1)).toBe(input('token'));
  await change('token', 'discard');
  await change('host', 'different');
  expect(input('token').value).toBe('');
  await change('token', 'discard again');
  await change('host', 'initial');
  expect(input('token').value).toBe('');
  await click('Save settings');
  expect(approve.mock.calls[0]?.[1].settings).not.toHaveProperty('token');
});

test('changing a prefilled boolean clears credentials and submits canonical text', async (): Promise<void> => {
  const { approve } = await show();
  await change('token', 'discard');
  const select = document.querySelector<HTMLButtonElement>('[role="combobox"]');
  if (!select) throw new Error('Missing boolean control');
  expect(select.textContent).toContain('False');
  select.click();
  await tick();
  const option = Array.from(document.querySelectorAll<HTMLElement>('[role="option"]')).find((item) => item.textContent.trim() === 'True');
  if (!option) throw new Error('Missing True');
  option.click();
  await tick();
  expect(input('token').value).toBe('');
  await click('Save settings');
  expect(approve.mock.calls[0]?.[1].settings).toEqual({ host: 'initial', local: 'true' });
});

test('page hide discards credentials and ignores a late approval', async (): Promise<void> => {
  const { approve } = await show();
  const response = Promise.withResolvers<Awaited<ReturnType<NativeSetup['approve']>>>();
  approve.mockReturnValueOnce(response.promise);
  await change('token', 'discard');
  await click('Save settings');
  expect(approve).toHaveBeenCalledOnce();
  window.dispatchEvent(new Event('pagehide'));
  expect(approve.mock.calls[0]?.[2].aborted).toBe(true);
  response.resolve({ kind: 'review', review: { status: 'ready', connector_id: 'catalog' } });
  await tick();
  expect(open).not.toHaveBeenCalled();
  expect(document.querySelector('form')).toBeNull();
});

test('expires the review and drops its controls', async (): Promise<void> => {
  vi.useFakeTimers();
  await show();
  await vi.advanceTimersByTimeAsync(60_000);
  expect(document.body.textContent).toContain('expired');
  expect(document.querySelector('form')).toBeNull();
});
