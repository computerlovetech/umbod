import { z } from 'zod';

const revisionId = z.uuidv4();
const originPattern = /^https:\/\/([a-z0-9.-]{1,253})\/?$/i;
const dnsLabel = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const numericSuffix = /^(?:[0-9]+|0x[0-9a-f]*)$/;

export const httpsOriginMessage = 'Enter an HTTPS origin with a DNS name and no port, path, query, credentials, or fragment.';
export const httpTokenMaxLength = 4096;
const bearerTokenSchema = z.string().max(httpTokenMaxLength).regex(/^[A-Za-z0-9._~+/-]+=*(?![\s\S])/);
const headerTokenSchema = z.string().min(1).max(httpTokenMaxLength).regex(/^[!-~]+$/);
export const slotSchema = z.string().regex(/^[a-z][a-z0-9_]{0,63}$/);
export const tokenHeadersSchema = z.record(slotSchema, z.string().min(1)).refine((headers) => Object.keys(headers).length <= 16);
const headerTokensSchema = z.record(slotSchema, headerTokenSchema).refine((tokens) => {
  const count = Object.keys(tokens).length;
  return count > 0 && count <= 16;
});
export const httpAuthenticationTypeSchema = z.enum(['none', 'bearer', 'header_token']);
export const selectableAuthenticationSchema = httpAuthenticationTypeSchema.exclude(['header_token']);

const tokenFields = {
  bearer: { schema: bearerTokenSchema, error: 'Enter a valid bearer token without spaces.' },
  header_token: { schema: headerTokenSchema, error: 'Enter 1–4096 visible ASCII characters without spaces.' }
} as const;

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
  token_headers: tokenHeadersSchema,
  authentication: metadata.nullable()
}).refine(({ token_headers, authentication }) =>
  !authentication || (Object.keys(token_headers).length > 0) === (authentication.authentication_type === 'header_token'));

export const portableHttpAuthenticationSchema = z.strictObject({
  active_revision_id: revisionId,
  targets: z.array(target).max(16).refine((targets) => new Set(targets.map(({ target_id }) => target_id)).size === targets.length)
});

const noAuthInput = z.strictObject({ origin: httpsOriginSchema, authentication_type: z.literal('none') });
const bearerInput = z.strictObject({ origin: httpsOriginSchema, authentication_type: z.literal('bearer'), bearer_token: bearerTokenSchema });
const headerInput = z.strictObject({ origin: httpsOriginSchema, authentication_type: z.literal('header_token'), header_tokens: headerTokensSchema });
export const approvedHttpTargetSchema = z.discriminatedUnion('authentication_type', [noAuthInput, bearerInput, headerInput]);

const revisionScope = { expected_active_revision_id: revisionId };
export const portableHttpAuthenticationUpdateSchema = z.discriminatedUnion('authentication_type', [
  noAuthInput.extend(revisionScope), bearerInput.extend(revisionScope), headerInput.extend(revisionScope)
]);

export type TokenField = Readonly<{
  slot: string;
  header?: string;
  value: string;
  error?: string;
}>;

export function credentialFields(
  type: HttpAuthenticationType, headers: Record<string, string>, tokens: Record<string, string>
): TokenField[] {
  if (type === 'none') return [];
  const field = tokenFields[type];
  const slots = type === 'bearer' ? ['bearer_token'] : Object.keys(headers);
  return slots.map((slot) => {
    const value = Object.hasOwn(tokens, slot) ? tokens[slot] : '';
    const error = field.schema.safeParse(value).success ? undefined : field.error;
    return { slot, header: headers[slot], value, error };
  });
}

export function httpTargetInput(origin: string, type: HttpAuthenticationType, fields: readonly TokenField[]): z.infer<typeof approvedHttpTargetSchema> {
  switch (type) {
    case 'none': return { origin, authentication_type: type };
    case 'bearer': return { origin, authentication_type: type, bearer_token: fields[0].value };
    case 'header_token': return { origin, authentication_type: type, header_tokens: Object.fromEntries(fields.map(({ slot, value }) => [slot, value])) };
  }
}

export const portableHttpAuthenticationRemoveSchema = z.strictObject({ expected_active_revision_id: revisionId });

export type PortableHttpAuthentication = z.infer<typeof portableHttpAuthenticationSchema>;
export type PortableHttpAuthenticationUpdate = z.infer<typeof portableHttpAuthenticationUpdateSchema>;
export type HttpAuthenticationType = z.infer<typeof httpAuthenticationTypeSchema>;
