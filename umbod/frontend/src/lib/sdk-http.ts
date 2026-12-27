import { z } from 'zod';

const originPattern = /^https:\/\/([a-z0-9.-]{1,253})\/?$/i;
const dnsLabel = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const numericSuffix = /^(?:[0-9]+|0x[0-9a-f]*)$/;

export const httpsOriginMessage = 'Enter an HTTPS origin with a DNS name and no port, path, query, credentials, or fragment.';
export const httpTokenMaxLength = 4096;
export const bearerTokenSchema = z.string().max(httpTokenMaxLength).regex(/^[A-Za-z0-9._~+/-]+=*(?![\s\S])/);
const headerTokenSchema = z.string().min(1).max(httpTokenMaxLength).regex(/^[!-~]+$/);
export const slotSchema = z.string().regex(/^[a-z][a-z0-9_]{0,63}$/);
export const tokenHeadersSchema = z.record(slotSchema, z.string().min(1)).refine((headers) => Object.keys(headers).length <= 16);
export const headerTokensSchema = z.record(slotSchema, headerTokenSchema).refine((tokens) => {
  const count = Object.keys(tokens).length;
  return count > 0 && count <= 16;
});
export const httpAuthenticationTypeSchema = z.enum(['none', 'bearer', 'oauth2', 'header_token']);
export const requirementSchema = z.enum(['unspecified', 'none', 'bearer', 'oauth2']);
export const scopesSchema = z.array(z.string().regex(/^[A-Za-z0-9._:/-]{1,128}$/)).max(32)
  .refine((scopes) => new Set(scopes).size === scopes.length);
export const targetRequirements = {
  token_headers: tokenHeadersSchema,
  authentication: requirementSchema.optional(),
  scopes: scopesSchema.optional()
};

export type HttpRequirements = z.infer<z.ZodObject<typeof targetRequirements>>;

const choices: Record<z.infer<typeof requirementSchema>, readonly HttpAuthenticationType[]> = {
  unspecified: ['none', 'bearer', 'oauth2'],
  none: ['none'],
  bearer: ['bearer', 'oauth2'],
  oauth2: ['oauth2']
};

export function allowedAuthentication(target: HttpRequirements): readonly HttpAuthenticationType[] {
  const requirement = target.authentication ?? 'unspecified';
  if (Object.keys(target.token_headers).length) return requirement === 'unspecified' && !target.scopes?.length ? ['header_token'] : [];
  return target.scopes?.length && requirement !== 'oauth2' ? [] : choices[requirement];
}

export function includesRequiredScopes(target: HttpRequirements, scopes: readonly string[]): boolean {
  return (target.scopes ?? []).every((scope) => scopes.includes(scope));
}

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

export const tokenEndpointSchema = z.string().max(2048).refine((value) => {
  const match = /^(https:\/\/[a-z0-9.-]+)(\/[a-z0-9._~/-]*)$/i.exec(value);
  if (!match || !httpsOriginSchema.safeParse(match[1]).success || /\.(localhost|local|internal|home\.arpa)$/i.test(match[1])) return false;
  return !match[2].includes('//') && !match[2].split('/').some((part) => part === '.' || part === '..');
});

export const oauthFields = {
  token_endpoint: tokenEndpointSchema,
  client_id: z.string().max(256).regex(/^[!-9;-~]+$/),
  client_secret: headerTokenSchema,
  scopes: scopesSchema
};
export type OAuthCredentials = z.infer<z.ZodObject<typeof oauthFields>>;

export type TokenField = Readonly<{
  slot: string;
  header?: string;
  value: string;
  error?: string;
}>;

export function credentialFields(
  type: HttpAuthenticationType, headers: Record<string, string>, tokens: Record<string, string>
): TokenField[] {
  if (type === 'none' || type === 'oauth2') return [];
  const field = tokenFields[type];
  const slots = type === 'bearer' ? ['bearer_token'] : Object.keys(headers);
  return slots.map((slot) => {
    const value = Object.hasOwn(tokens, slot) ? tokens[slot] : '';
    const error = field.schema.safeParse(value).success ? undefined : field.error;
    return { slot, header: headers[slot], value, error };
  });
}

export type HttpAuthenticationType = z.infer<typeof httpAuthenticationTypeSchema>;
