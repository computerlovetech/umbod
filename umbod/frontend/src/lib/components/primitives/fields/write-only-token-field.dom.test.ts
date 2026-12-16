import { mount, tick, unmount } from 'svelte';
import { expect, test, vi } from 'vitest';
import WriteOnlyTokenField from './WriteOnlyTokenField.svelte';

const entryCases = [
  { entry: 'required', required: true, description: undefined },
  { entry: 'optional', required: false, description: undefined },
  { entry: 'retain', required: false, description: 'Leave blank to keep the existing secret.' },
  { entry: 'replace', required: false, description: 'Enter a new token to save changes.' }
] as const;

test.each(entryCases)('renders a blank password field with $entry entry guidance', async ({ entry, required, description }): Promise<void> => {
  const form = document.createElement('form');
  const field = mount(WriteOnlyTokenField, { target: form, props: { id: 'bearer', name: 'bearerToken', label: 'Bearer token', entry } });
  try {
    await tick();
    const input = form.querySelector('input');
    const label = form.querySelector('label');
    if (!input || !label) throw new Error('Missing bearer token control');

    expect(label.textContent).toBe('Bearer token');
    expect(label.htmlFor).toBe(input.id);
    expect(input.type).toBe('password');
    expect(input.autocomplete).toBe('new-password');
    expect(input.required).toBe(required);
    expect(new FormData(form).get('bearerToken')).toBe('');
    const descriptionId = input.getAttribute('aria-describedby');
    expect(descriptionId ? form.querySelector(`#${descriptionId}`)?.textContent : undefined).toBe(description);

    input.value = 'new-token';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    expect(new FormData(form).get('bearerToken')).toBe('new-token');
  } finally {
    await unmount(field);
  }
});

test('forwards a fresh draft and associates the validation error in place of replacement guidance', async (): Promise<void> => {
  const target = document.createElement('div');
  const change = vi.fn<(value: string) => void>();
  const field = mount(WriteOnlyTokenField, {
    target,
    props: { id: 'bearer', name: 'bearer_token', label: 'Bearer token', entry: 'replace', draft: { value: '', change }, error: 'Invalid token.' }
  });
  try {
    await tick();
    const input = target.querySelector('input');
    if (!input) throw new Error('Missing bearer token control');

    expect(input.getAttribute('aria-invalid')).toBe('true');
    expect(target.querySelector(`#${input.getAttribute('aria-describedby')}`)?.textContent).toBe('Invalid token.');
    expect(target.textContent).not.toContain('Enter a new token to save changes.');

    input.value = 'new-token';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    expect(change).toHaveBeenCalledExactlyOnceWith('new-token');
  } finally {
    await unmount(field);
  }
});
