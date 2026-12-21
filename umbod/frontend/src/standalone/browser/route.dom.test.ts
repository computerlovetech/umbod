import { flushSync, unmount } from 'svelte';
import { afterEach, expect, test, vi } from 'vitest';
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

function open(input: string, topLevel: boolean): ReturnType<typeof vi.fn<typeof fetch>> {
  const send = vi.fn<typeof fetch>().mockResolvedValue(new Response(null, { status: 404 }));
  vi.stubGlobal('fetch', send);
  const location = new URL(input, 'https://workspace.example');
  current = flushSync(() => mountBrowserReview(document.body, location, topLevel));
  return send;
}

test.each([path, proposal, `/api/admin/action-reviews/${id}/review`])('loads only the corresponding review for %s', (input): void => {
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
