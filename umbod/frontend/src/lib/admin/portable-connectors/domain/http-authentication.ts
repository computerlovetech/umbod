import { z } from 'zod';

const revisionId = z.uuidv4();
const originPattern = /^https:\/\/([a-z0-9.-]{1,253})\/?$/i;
const dnsLabel = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const numericSuffix = /^(?:[0-9]+|0x[0-9a-f]*)$/;

export const httpsOriginMessage = 'Enter an HTTPS origin with a DNS name and no port, path, query, credentials, or fragment.';
export const bearerTokenMaxLength = 4096;
export const bearerTokenSchema = z.string().max(bearerTokenMaxLength).regex(/^[A-Za-z0-9._~+/-]+=*(?![\s\S])/);
export const httpAuthenticationTypeSchema = z.enum(['none', 'bearer']);

export const httpsOriginSchema = z.string().trim().transform((value, context): string => {
  const hostname = originPattern.exec(value)?.[1]?.toLowerCase();
  const labels = hostname?.split('.') ?? [];
  if (hostname && labels.length > 1 && labels.every((label) => dnsLabel.test(label)) &&
      !numericSuffix.test(labels.at(-1) ?? '')) return `https://${hostname}`;
  context.addIssue({ code: 'custom', message: httpsOriginMessage });
  return z.NEVER;
});

const metadata = z.strictObject({ origin: httpsOriginSchema, authentication_type: httpAuthenticationTypeSchema });
const target = z.strictObject({
  target_id: z.string().regex(/^[a-z][a-z0-9_]{0,63}$/),
  description: z.string().trim().min(1).max(256),
  authentication: metadata.nullable()
});

export const portableHttpAuthenticationSchema = z.strictObject({
  active_revision_id: revisionId,
  targets: z.array(target).max(16).refine((targets) => new Set(targets.map(({ target_id }) => target_id)).size === targets.length)
});

const updateScope = { expected_active_revision_id: revisionId, origin: httpsOriginSchema };
export const portableHttpAuthenticationUpdateSchema = z.discriminatedUnion('authentication_type', [
  z.strictObject({ ...updateScope, authentication_type: z.literal('none') }),
  z.strictObject({ ...updateScope, authentication_type: z.literal('bearer'), bearer_token: bearerTokenSchema })
]);

export const portableHttpAuthenticationRemoveSchema = z.strictObject({ expected_active_revision_id: revisionId });

export type PortableHttpAuthentication = z.infer<typeof portableHttpAuthenticationSchema>;
export type PortableHttpAuthenticationUpdate = z.infer<typeof portableHttpAuthenticationUpdateSchema>;
export type HttpAuthenticationType = z.infer<typeof httpAuthenticationTypeSchema>;
