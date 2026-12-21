import { z } from 'zod';
import { portableSetupReviewSchema } from '#lib/admin/portable-connectors/domain/portable-setup.js';

const pending = z.object({
  result: z.strictObject({
    operation: z.enum(['prepare_connector_setup', 'update_connector_configuration']),
    result: z.strictObject({
      status: z.literal('waiting_for_user'),
      setup_id: z.uuid(),
      expires_at: z.iso.datetime({ offset: true }).optional(),
      review_url: z.string().regex(/^https?:\/\/[^/\\@?#\s\p{Cc}]+\/[^\\?#\s\p{Cc}]*$/iu).pipe(z.url({ protocol: /^https?$/ }))
    })
  })
});

export type Request = { id: string; url: string; portable: boolean };

export function setupRequest(content: unknown): Request | undefined {
  const result = pending.safeParse(content);
  if (!result.success) return;
  const { setup_id: id, review_url: url } = result.data.result.result;
  const link = new URL(url);
  if (link.protocol !== 'https:' && !['localhost', '127.0.0.1', '[::1]'].includes(link.hostname)) return;
  const path = url.slice(url.indexOf('/', link.protocol.length + 2));
  const portable = path === `/setup/${id}`;
  if (!portable && !['native', 'mcp'].some((kind) => path === `/setup/${kind}/${id}`)) return;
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
