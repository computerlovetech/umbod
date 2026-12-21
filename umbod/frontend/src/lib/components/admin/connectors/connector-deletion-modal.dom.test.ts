import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import { completed, pending, reference } from '#lib/components/deletion-review/review.test-support.js';
import { stubDeletionReview } from '#lib/components/deletion-review/workspace.test-support.js';
import ConnectorDeletionModal from './ConnectorDeletionModal.svelte';

const { beforeNavigate } = vi.hoisted(() => ({
  beforeNavigate: vi.fn<(handler: (event: { cancel: () => void }) => void) => void>()
}));
vi.mock('$app/navigation', () => ({ beforeNavigate }));

const approve = 'Permanently delete connector';
const target = document.createElement('main');
let instance: ReturnType<typeof mount>;

function open(): { onclose: ReturnType<typeof vi.fn>; ondeleted: ReturnType<typeof vi.fn> } {
  const handlers = { onclose: vi.fn(), ondeleted: vi.fn() };
  document.body.append(target);
  instance = flushSync(() => mount(ConnectorDeletionModal, {
    target, props: { connectorKind: 'downstream_mcp', connectorId: 'calendar', ...handlers }
  }));
  return handlers;
}

function button(name: string): HTMLButtonElement {
  const match = [...target.querySelectorAll('button')].find((element) =>
    element.textContent?.trim() === name || element.getAttribute('aria-label') === name);
  if (!match) throw new Error(`Missing button: ${name}`);
  return match;
}

afterEach(async () => {
  await unmount(instance);
  target.remove();
  vi.unstubAllGlobals();
});

it('seeds one named dialog without a GET, guards navigation and completes once', async () => {
  const { decide } = stubDeletionReview('downstream_mcp', 'calendar');
  const response = Promise.withResolvers<Response>();
  decide.mockReturnValueOnce(response.promise);
  const { onclose, ondeleted } = open();
  await vi.waitFor(() => button(approve));
  const dialogs = target.querySelectorAll('dialog[open]');
  expect(dialogs).toHaveLength(1);
  expect(document.getElementById(dialogs[0].getAttribute('aria-labelledby') ?? '')?.textContent).toBe('Review connector deletion');
  expect(target.textContent).toContain('Delete saved credentials.');
  expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/admin/connector-deletion-reviews', expect.objectContaining({
    method: 'POST', credentials: 'same-origin', mode: 'same-origin', cache: 'no-store', redirect: 'error'
  }));
  const submit = button(approve);
  flushSync(() => { submit.click(); submit.click(); });
  expect(button('Close').disabled).toBe(true);
  const cancel = vi.fn();
  beforeNavigate.mock.lastCall?.[0]({ cancel });
  expect(cancel).toHaveBeenCalledOnce();
  response.resolve(Response.json(completed()));
  await vi.waitFor(() => expect(ondeleted).toHaveBeenCalledOnce());
  expect(decide).toHaveBeenCalledExactlyOnceWith({ decision: 'approve' });
  expect(onclose).not.toHaveBeenCalled();
});

it('dismisses without deciding and ignores a late preparation', async () => {
  const { prepare, decide } = stubDeletionReview('downstream_mcp', 'calendar');
  const response = Promise.withResolvers<Response>();
  prepare.mockReturnValueOnce(response.promise);
  const { onclose, ondeleted } = open();
  button('Close').click();
  response.resolve(Response.json(pending()));
  await response.promise;
  expect(vi.mocked(fetch).mock.calls[0][1]?.signal?.aborted).toBe(true);
  expect(onclose).toHaveBeenCalledOnce();
  expect(decide).not.toHaveBeenCalled();
  expect(ondeleted).not.toHaveBeenCalled();
});

it('blocks approval when preparation returns a completed review', async () => {
  const { prepare, decide } = stubDeletionReview('downstream_mcp', 'calendar');
  prepare.mockResolvedValueOnce(Response.json(completed()));
  const { ondeleted } = open();
  await vi.waitFor(() => expect(target.querySelector('[role=alert]')).not.toBeNull());
  expect(target.textContent).not.toContain(approve);
  expect(ondeleted).not.toHaveBeenCalled();
  expect(decide).not.toHaveBeenCalled();
});

it('only closes cancellation on an authoritative response', async () => {
  const { decide } = stubDeletionReview('downstream_mcp', 'calendar');
  decide.mockResolvedValueOnce(Response.json({ ...pending(), status: 'stale', next_action: 'new_request' }));
  const { onclose, ondeleted } = open();
  await vi.waitFor(() => button('Cancel deletion'));
  button('Cancel deletion').click();
  await vi.waitFor(() => expect(target.textContent).toContain('permissions changed'));
  expect(ondeleted).not.toHaveBeenCalled();
  expect(onclose).not.toHaveBeenCalled();
  expect(target.textContent).not.toContain(approve);
});

it.each([
  { connector_kind: 'downstream_mcp', connector_id: 'other' },
  { connector_kind: 'portable', connector_id: 'calendar' }
])('does not trust a valid receipt for a different connector %j', async (connector) => {
  const { decide } = stubDeletionReview('downstream_mcp', 'calendar');
  decide.mockResolvedValueOnce(Response.json({
    ...completed(), target: { ...pending().target, ...connector }, receipt: { connector, deleted: true }
  }));
  const { ondeleted } = open();
  await vi.waitFor(() => button(approve));
  button(approve).click();
  await vi.waitFor(() => button('Check status'));
  expect(target.textContent).not.toContain(approve);
  expect(ondeleted).not.toHaveBeenCalled();
});

it('inspects a lost result without resubmitting and accepts only a matching completion', async () => {
  const { decide } = stubDeletionReview('downstream_mcp', 'calendar');
  decide.mockRejectedValueOnce(new Error('private'));
  const { ondeleted } = open();
  await vi.waitFor(() => button(approve));
  button(approve).click();
  await vi.waitFor(() => button('Check status'));
  expect(target.textContent).not.toContain(approve);
  expect(target.textContent).not.toContain('private');
  expect(fetch).toHaveBeenLastCalledWith(`/api/admin/connector-deletion-reviews/${reference.interactionId}`, expect.objectContaining({ method: 'GET' }));
  vi.mocked(fetch).mockResolvedValueOnce(Response.json(completed()));
  button('Check status').click();
  await vi.waitFor(() => expect(ondeleted).toHaveBeenCalledOnce());
  expect(decide).toHaveBeenCalledOnce();
});
