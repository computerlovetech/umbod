import { z } from 'zod';
import { settingValues } from '#lib/admin/configuration-contract.js';
import { sdkSetupProgressSchema } from '#lib/admin/sdk-connectors/domain/sdk-setup.js';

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

export type Request = { id: string; url: string; sdk: boolean };

export function setupRequest(content: unknown): Request | undefined {
  const result = pending.safeParse(content);
  if (!result.success) return;
  const { setup_id: id, review_url: url } = result.data.result.result;
  const link = new URL(url);
  if (link.protocol !== 'https:' && !['localhost', '127.0.0.1', '[::1]'].includes(link.hostname)) return;
  const path = url.slice(url.indexOf('/', link.protocol.length + 2));
  const sdk = path === `/setup/${id}`;
  if (!sdk && path !== `/setup/mcp/${id}`) return;
  return { id, url, sdk };
}

const identity = { connector_id: z.uuid(), active_revision_id: z.uuid() };
const responseSchema = z.union([
  z.strictObject({ ...identity, status: z.literal('ready'), published: z.boolean() }),
  z.strictObject({ ...identity, status: z.literal('published') }),
  sdkSetupProgressSchema
]);
export type Response = z.infer<typeof responseSchema>;
export type Proposal = Extract<Response, { status: 'waiting_for_user' }>;
export type Pin = Pick<Proposal, 'connector_id' | 'active_revision_id'>;

export const setupAction = z.discriminatedUnion('action', [
  z.strictObject({ action: z.literal('review') }),
  z.strictObject({ action: z.literal('save'), ...identity, configuration: settingValues }),
  z.strictObject({ action: z.literal('publish'), ...identity })
]);
export type Action = z.infer<typeof setupAction>;

export function setupResponse(payload: unknown, configuration: unknown): Response | undefined {
  if (!payload || typeof payload !== 'object' || !('status' in payload)) return;
  return responseSchema.safeParse(payload.status === 'waiting_for_user' ? { ...payload, configuration } : payload).data;
}

export interface SetupHost {
  execute(id: string, action: Action, signal: AbortSignal): Promise<Response | undefined>;
  open(url: string): Promise<boolean>;
}
