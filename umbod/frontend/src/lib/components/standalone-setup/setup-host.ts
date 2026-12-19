import { z } from 'zod';
import { portableSetupReviewSchema } from '#lib/admin/portable-connectors/domain/portable-setup.js';

const pending = z.object({
  result: z.object({
    operation: z.literal('prepare_connector_setup'),
    result: z.object({
      status: z.literal('waiting_for_user'),
      setup_id: z.uuid(),
      review_url: z.url({ protocol: /^https?$/ })
    })
  })
});

export type Request = { id: string; url: string; portable: boolean };

export function setupRequest(content: unknown): Request | undefined {
  const result = pending.safeParse(content);
  if (!result.success) return;
  const { setup_id: id, review_url: url } = result.data.result.result;
  const link = new URL(url);
  if (link.username || link.password || link.search || link.hash) return;
  if (link.protocol !== 'https:' && !['localhost', '127.0.0.1', '[::1]'].includes(link.hostname)) return;
  const portable = link.pathname === `/setup/${id}`;
  if (!portable && !['native', 'mcp'].some((kind) => link.pathname === `/setup/${kind}/${id}`)) return;
  return { id, url, portable };
}

const identity = { connector_id: z.uuid(), active_revision_id: z.uuid() };
const receipt = z.strictObject({ ...identity, status: z.enum(['ready', 'published']) });
const responseSchema = z.union([receipt, portableSetupReviewSchema]);
export type Response = z.infer<typeof responseSchema>;
export type Proposal = Extract<Response, { status: 'waiting_for_user' }>;
export type Pin = Pick<Proposal, 'connector_id' | 'active_revision_id'>;

export type Action =
  | { action: 'review' }
  | ({ action: 'save'; configuration: Record<string, string> } & Pin)
  | ({ action: 'publish' } & Pin);

export function setupResponse(payload: unknown, configuration: unknown): Response | undefined {
  if (!payload || typeof payload !== 'object' || !('status' in payload)) return;
  return responseSchema.safeParse(payload.status === 'waiting_for_user' ? { ...payload, configuration } : payload).data;
}

export interface SetupHost {
  execute(id: string, action: Action, signal: AbortSignal): Promise<Response | undefined>;
  open(url: string): Promise<boolean>;
}
