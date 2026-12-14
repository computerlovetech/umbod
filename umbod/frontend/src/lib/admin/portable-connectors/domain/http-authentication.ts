import { z } from 'zod';

import {
  allowedAuthentication, bearerTokenSchema, headerTokensSchema, httpAuthenticationTypeSchema, httpsOriginSchema,
  includesRequiredScopes, oauthFields, requirementSchema, scopesSchema, tokenEndpointSchema, tokenHeadersSchema,
  type HttpAuthenticationType, type OAuthCredentials, type TokenField
} from '#lib/portable-http.js';

const revisionId = z.uuidv4();
const metadata = z.discriminatedUnion('authentication_type', [
  z.strictObject({ origin: httpsOriginSchema, authentication_type: httpAuthenticationTypeSchema.exclude(['oauth2']) }),
  z.strictObject({
    origin: httpsOriginSchema, authentication_type: z.literal('oauth2'),
    token_endpoint: tokenEndpointSchema, scopes: scopesSchema
  })
]);
const target = z.strictObject({
  target_id: z.string().regex(/^[a-z][a-z0-9_]{0,63}$/),
  description: z.string().trim().min(1).max(256),
  token_headers: tokenHeadersSchema,
  authentication_requirement: requirementSchema.optional(),
  scopes: scopesSchema.optional(),
  authentication: metadata.nullable(),
  credentials_unavailable: z.literal(true).optional()
}).refine(({ token_headers, authentication_requirement, scopes, authentication, credentials_unavailable }) => {
  if (credentials_unavailable && authentication) return false;
  const declaration = { token_headers, authentication: authentication_requirement, scopes };
  const allowed = allowedAuthentication(declaration);
  if (!authentication) return allowed.length > 0;
  return allowed.includes(authentication.authentication_type) && (authentication.authentication_type !== 'oauth2' || includesRequiredScopes(declaration, authentication.scopes));
});

export const portableHttpAuthenticationSchema = z.strictObject({
  active_revision_id: revisionId,
  targets: z.array(target).max(16).refine((targets) => new Set(targets.map(({ target_id }) => target_id)).size === targets.length)
});

const noAuthInput = z.strictObject({ origin: httpsOriginSchema, authentication_type: z.literal('none') });
const bearerInput = z.strictObject({ origin: httpsOriginSchema, authentication_type: z.literal('bearer'), bearer_token: bearerTokenSchema });
const headerInput = z.strictObject({ origin: httpsOriginSchema, authentication_type: z.literal('header_token'), header_tokens: headerTokensSchema });
const oauthInput = z.strictObject({ origin: httpsOriginSchema, authentication_type: z.literal('oauth2'), ...oauthFields });
export const approvedHttpTargetSchema = z.discriminatedUnion('authentication_type', [noAuthInput, bearerInput, headerInput, oauthInput]);

const revisionScope = { expected_active_revision_id: revisionId };
export const portableHttpAuthenticationUpdateSchema = z.discriminatedUnion('authentication_type', [
  noAuthInput.extend(revisionScope), bearerInput.extend(revisionScope), headerInput.extend(revisionScope), oauthInput.extend(revisionScope)
]);

export function httpTargetInput(draft: {
  destination: string | undefined; authenticationType: HttpAuthenticationType; fields: readonly TokenField[]; oauth: OAuthCredentials;
}): z.infer<typeof approvedHttpTargetSchema> {
  const { authenticationType: type, fields } = draft;
  const origin = draft.destination ?? '';
  switch (type) {
    case 'oauth2': return { origin, authentication_type: type, ...draft.oauth };
    case 'none': return { origin, authentication_type: type };
    case 'bearer': return { origin, authentication_type: type, bearer_token: fields[0].value };
    case 'header_token': return { origin, authentication_type: type, header_tokens: Object.fromEntries(fields.map(({ slot, value }) => [slot, value])) };
  }
}

export const portableHttpAuthenticationRemoveSchema = z.strictObject({ expected_active_revision_id: revisionId });

export type PortableHttpAuthentication = z.infer<typeof portableHttpAuthenticationSchema>;
export type PortableHttpAuthenticationUpdate = z.infer<typeof portableHttpAuthenticationUpdateSchema>;
