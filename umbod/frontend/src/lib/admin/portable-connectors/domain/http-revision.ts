import { z } from 'zod';
import { approvedHttpTargetSchema } from './http-authentication.js';
import { allowedAuthentication, httpAuthenticationTypeSchema, httpsOriginSchema, includesRequiredScopes, scopesSchema, slotSchema, targetRequirements, tokenEndpointSchema } from '#lib/portable-http.js';

const dependencyTarget = z.strictObject({
  target_id: slotSchema,
  description: z.string(),
  ...targetRequirements,
  token_endpoint: tokenEndpointSchema.nullish(),
  approved_scopes: scopesSchema.optional(),
  action: z.enum(['retain', 'configure', 'remove']),
  binding_exists: z.boolean(),
  origin: httpsOriginSchema.nullable(),
  authentication_type: httpAuthenticationTypeSchema.nullable()
}).refine((target) => {
  const { action, origin, authentication_type, token_endpoint, approved_scopes } = target;
  if (origin && !target.binding_exists) return false;
  if ((origin === null) !== (authentication_type === null)) return false;
  if (authentication_type === 'oauth2' ? !token_endpoint || !approved_scopes : token_endpoint || approved_scopes?.length) return false;
  const allowed = allowedAuthentication(target);
  if (!allowed.length || action !== 'retain') return allowed.length > 0;
  return !!authentication_type && allowed.includes(authentication_type) &&
    (authentication_type !== 'oauth2' || includesRequiredScopes(target, approved_scopes ?? []));
});

const operationRequest = z.strictObject({
  method: z.enum(['GET', 'HEAD', 'DELETE', 'POST', 'PUT', 'PATCH']),
  target: slotSchema,
  path: z.string().startsWith('/')
});
const operationChange = z.strictObject({
  name: z.string().min(1),
  changed_fields: z.array(z.string().min(1)),
  before: operationRequest.nullable(),
  after: operationRequest.nullable()
}).refine(({ before, after }) => !!before || !!after);

export const httpDependencies = {
  raw_http: z.boolean(),
  operations: z.array(operationChange).refine((changes) => new Set(changes.map(({ name }) => name)).size === changes.length),
  targets: z.array(dependencyTarget).refine((targets) => new Set(targets.map(({ target_id }) => target_id)).size === targets.length)
};

export const httpReplacements = {
  http_authentication: z.record(slotSchema, approvedHttpTargetSchema)
};
