import { stubDecisionLocks } from '#lib/components/standalone-setup/decision-locks.test-support.js';
import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import DeletionReview from './DeletionReview.svelte';
import { completed, pending, reference } from './review.test-support.js';

const target = document.createElement('main');
let instance: ReturnType<typeof mount>;

function open(send: typeof fetch): void {
  vi.stubGlobal('fetch', send);
  stubDecisionLocks();
  document.body.append(target);
  instance = flushSync(() => mount(DeletionReview, { target, props: reference }));
}

function button(label: string): HTMLButtonElement {
  const match = [...target.querySelectorAll('button')].find((node) => node.textContent?.trim() === label);
  if (!match) throw new Error(`Missing button: ${label}`);
  return match;
}

afterEach(async () => {
  await unmount(instance);
  target.remove();
  localStorage.clear();
  vi.unstubAllGlobals();
});

it('shows server effects and sends one explicit browser decision', async (): Promise<void> => {
  const send = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(Response.json(pending()))
    .mockResolvedValueOnce(Response.json(completed()));
  open(send);
  await vi.waitFor(() => expect(target.textContent).toContain('Delete saved credentials.'));
  expect(target.textContent).toContain('Remove all personal connections.');
  expect(target.textContent).toContain('<img src=x>');
  expect(target.querySelector('img')).toBeNull();
  for (const label of ['calendar', 'Downstream MCP', 'Personal', 'Published']) expect(target.textContent).toContain(label);
  const path = `/api/admin/connector-deletion-reviews/${reference.interactionId}`;
  const privacy = { credentials: 'same-origin', mode: 'same-origin', cache: 'no-store', redirect: 'error' };
  expect(send).toHaveBeenCalledExactlyOnceWith(path, expect.objectContaining({ method: 'GET', ...privacy }));
  const approve = button('Permanently delete connector');
  approve.click();
  approve.click();
  await vi.waitFor(() => expect(target.querySelector('[role=status]')?.textContent).toMatch(/deleted/i));
  const posts = send.mock.calls.filter(([, options]) => options?.method === 'POST');
  expect(posts).toMatchObject([
    [`${path}/decision`, { ...privacy, body: JSON.stringify({ decision: 'approve' }) }]
  ]);
  expect(new Headers(posts[0][1]?.headers).get('X-Umbod-Web-Request')).toBe('1');
  expect(target.querySelector('button')).toBeNull();
});

it('offers only a read after access loss and does not expose errors', async () => {
  const send = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(new Response('private', { status: 403 }))
    .mockResolvedValueOnce(Response.json(completed()));
  open(send);
  await vi.waitFor(() => button('Check status'));
  expect(target.textContent).not.toContain('private');
  expect(target.querySelectorAll('button')).toHaveLength(1);
  button('Check status').click();
  await vi.waitFor(() => expect(target.querySelector('[role=status]')?.textContent).toMatch(/deleted/i));
  expect(send.mock.calls.every(([, options]) => options?.method === 'GET')).toBe(true);
});

it('hides the review on pagehide without posting a decision', async () => {
  const send = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json(pending()));
  open(send);
  await vi.waitFor(() => button('Cancel deletion'));
  window.dispatchEvent(new Event('pagehide'));
  expect(target.querySelector('button')).toBeNull();
  expect(target.textContent).not.toContain('calendar');
  expect(send).toHaveBeenCalledTimes(1);
});
