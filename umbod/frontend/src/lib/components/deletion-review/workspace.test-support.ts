import { stubDecisionLocks } from '#lib/components/standalone-setup/decision-locks.test-support.js';
import { vi } from 'vitest';
import { decisionSchema, prepareSchema } from './domain/review.js';
import { completed, pending } from './review.test-support.js';

export function stubDeletionReview(kind: 'downstream_mcp' | 'portable', rawId: string): {
  prepare: ReturnType<typeof vi.fn>;
  decide: ReturnType<typeof vi.fn>;
} {
  localStorage.clear();
  stubDecisionLocks();
  const prior = globalThis.fetch;
  const path = '/api/admin/connector-deletion-reviews';
  const connector = { connector_kind: kind, connector_id: kind === 'portable' ? `portable:${rawId}` : rawId };
  const initial = pending();
  const review = { ...initial, target: { ...initial.target, ...connector } };
  const interaction = `${path}/${review.interaction_id}`;
  const prepare = vi.fn<(body: unknown) => Promise<Response>>(() => Promise.resolve(Response.json(review)));
  const decide = vi.fn(({ decision }: { decision: string }): Promise<Response> => Promise.resolve(Response.json(
    decision === 'cancel'
      ? { ...review, status: 'cancelled', next_action: 'new_request' }
      : { ...completed(), target: review.target, receipt: { connector, deleted: true } }
  )));
  vi.stubGlobal('fetch', vi.fn<typeof fetch>((url, options): Promise<Response> => {
    if (url === path && typeof options?.body === 'string') return prepare(prepareSchema.parse(JSON.parse(options.body)));
    if (url === interaction && options?.method === 'GET') return Promise.resolve(Response.json(review));
    if (url === `${interaction}/decision` && typeof options?.body === 'string') {
      return decide(decisionSchema.parse(JSON.parse(options.body)));
    }
    return prior(url, options);
  }));
  return { prepare, decide };
}
