import { flushSync, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
import { groupReview, namespaceReview } from '#lib/components/deletion-review/review.test-support.js';
import { mountBrowserReview } from './route.js';

const id = 'a0cb9a25-f916-4976-a09c-b19449d1709c';
const path = `/api/admin/connector-deletion-reviews/${id}/review`;
const proposal = `/api/admin/connector-proposals/${id}/review`;
let current: ReturnType<typeof mountBrowserReview>;

afterEach(async (): Promise<void> => {
  if (current) await unmount(current);
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

function open(input: string, topLevel: boolean, response?: Response): ReturnType<typeof vi.fn<typeof fetch>> {
  const send = vi.fn<typeof fetch>().mockResolvedValue(response ?? new Response(null, { status: 404 }));
  vi.stubGlobal('fetch', send);
  const location = new URL(input, 'https://workspace.example');
  current = flushSync(() => mountBrowserReview(document.body, location, topLevel));
  return send;
}

test.each([
  [groupReview('team', 'Operators', 2), 'group'],
  [namespaceReview(crypto.randomUUID(), '<img src=x>', 2, 4), 'namespace']
] as const)('resolves $1 deletion from one authenticated action read', async (review, label): Promise<void> => {
  const action = `/api/admin/action-reviews/${id}`;
  const send = open(action + '/review', true, Response.json({ ...review, interaction_id: id }));
  await vi.waitFor(() => expect(document.body.textContent).toContain('Permanently delete ' + label));
  expect(send).toHaveBeenCalledExactlyOnceWith(action, expect.objectContaining({ method: 'GET' }));
  expect(document.querySelector('img')).toBeNull();
});

test.each([path, proposal])('loads only the corresponding review for %s', (input): void => {
  expect(open(input, true)).toHaveBeenCalledExactlyOnceWith(
    input.replace('/review', ''), expect.objectContaining({ method: 'GET' })
  );
});

test.each([
  `${proposal}?`, `${proposal}#`, proposal.replace(id, id.toUpperCase()),
  `${path}?decision=approve`, `${path}#other`, `${path}/more`, path.replace(id, 'bad'),
  path.replace(id, id.replace('-4976', '-1976')), path.replace('/review', '/decision')
])('rejects invalid review URL %s', (input): void => {
  expect(open(input, true)).not.toHaveBeenCalled();
  expect(current).toBeUndefined();
});

test('rejects a framed browser review', (): void => {
  expect(open(path, false)).not.toHaveBeenCalled();
  expect(current).toBeUndefined();
});
