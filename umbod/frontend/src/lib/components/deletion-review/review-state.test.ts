import { afterEach, expect, it, vi } from 'vitest';
import type { Review, Reviews } from './domain/review.js';
import { ReviewState } from './review-state.svelte.js';
import { completed, pending, reference } from './review.test-support.js';

function fakeMarkers() {
  return {
    pending: vi.fn().mockReturnValue(undefined),
    begin: vi.fn().mockResolvedValue({ value: 'claimed', target: '' }),
    clear: vi.fn().mockResolvedValue(true)
  };
}

function setup(): { state: ReviewState; api: ReturnType<typeof fakeReviews> } {
  const api = fakeReviews();
  return { state: new ReviewState(api, fakeMarkers()), api };
}

function fakeReviews() {
  return {
    inspect: vi.fn<Reviews['inspect']>().mockResolvedValue(pending()),
    decide: vi.fn<Reviews['decide']>().mockResolvedValue(completed())
  };
}

afterEach(() => {
  vi.useRealTimers();
});

it('blocks repeat decisions while submitting and reconciles a lost receipt by inspection', async () => {
  const { state, api } = setup();
  const result = Promise.withResolvers<Review>();
  api.decide.mockReturnValueOnce(result.promise);
  state.open(reference);
  await vi.waitFor(() => expect(state.ready).toBe(true));
  const first = state.decide('approve');
  await state.decide('cancel');
  api.inspect.mockResolvedValueOnce(completed());
  result.reject(new Error());
  await first;
  expect(state.message).toMatch(/permanently deleted/);
  expect(api.decide).toHaveBeenCalledTimes(1);
  expect(api.inspect).toHaveBeenCalledTimes(2);
  state.close();
});

it('never re-enables actions on pending reads after an uncertain decision, even on restore', async () => {
  const { state, api } = setup();
  api.decide.mockRejectedValueOnce(new Error());
  state.open(reference);
  await vi.waitFor(() => expect(state.ready).toBe(true));
  await state.decide('cancel');
  expect(state.canCheck).toBe(true);
  state.close();
  state.open(reference);
  await vi.waitFor(() => expect(state.canCheck).toBe(true));
  await state.decide('approve');
  expect(api.decide).toHaveBeenCalledTimes(1);
  state.close();
});

it('rejects approval at the exact deadline before the timer runs', async () => {
  vi.useFakeTimers();
  const { state, api } = setup();
  const review = pending();
  api.inspect.mockResolvedValue(review);
  state.open(reference);
  await vi.advanceTimersByTimeAsync(0);
  expect(state.ready).toBe(true);
  vi.setSystemTime(Date.parse(review.expires_at));
  await state.decide('approve');
  expect(api.decide).not.toHaveBeenCalled();
  expect(state.ready).toBe(false);
  state.close();
});

it('expires an idle review and reconciles by reading status without a decision', async () => {
  vi.useFakeTimers();
  const { state, api } = setup();
  const review = { ...pending(), expires_at: new Date(Date.now() + 500).toISOString() };
  api.inspect.mockResolvedValueOnce(review).mockResolvedValueOnce({ ...review, status: 'expired', next_action: 'new_request' });
  state.open(reference);
  await vi.advanceTimersByTimeAsync(0);
  expect(state.ready).toBe(true);
  await vi.advanceTimersByTimeAsync(500);
  expect(state.ready).toBe(false);
  expect(state.message).toMatch(/expired/);
  expect(api.decide).not.toHaveBeenCalled();
  state.close();
});

it('does not rearm a prepared review when a later read extends its original deadline', async () => {
  vi.useFakeTimers();
  const api = fakeReviews();
  const initial = { ...pending(), expires_at: new Date(Date.now() + 500).toISOString() };
  const state = new ReviewState(api, fakeMarkers(), { initial, onfinish: vi.fn() });
  state.open(reference);
  expect(state.ready).toBe(true);
  expect(api.inspect).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(500);
  expect(api.inspect).toHaveBeenCalledOnce();
  expect(state.ready).toBe(false);
  await state.decide('approve');
  expect(api.decide).not.toHaveBeenCalled();
  state.close();
});

it('disarms an open view when another administrator cancels', async () => {
  vi.useFakeTimers();
  const { state, api } = setup();
  state.open(reference);
  await vi.advanceTimersByTimeAsync(0);
  api.inspect.mockResolvedValue({ ...pending(), status: 'cancelled', next_action: 'new_request' });
  await vi.advanceTimersByTimeAsync(10_000);
  expect(state.ready).toBe(false);
  expect(state.message).toMatch(/cancelled/);
  state.close();
});

it('ignores a late response from a closed interaction', async () => {
  const { state, api } = setup();
  const response = Promise.withResolvers<Review>();
  api.inspect.mockReturnValueOnce(response.promise);
  state.open(reference);
  state.close();
  response.resolve(pending());
  await response.promise;
  expect(state.review).toBeUndefined();
  expect(state.ready).toBe(false);
});
