import { z } from 'zod';
import { approvedHttpTargetSchema } from './http-authentication.js';
import { allowedAuthentication, httpAuthenticationTypeSchema, httpsOriginSchema, slotSchema, targetRequirements } from '#lib/portable-http.js';

const proposedTarget = z.strictObject({
  target_id: z.string().regex(/^[a-z][a-z0-9_]{0,63}$/),
  description: z.string(),
  origin: httpsOriginSchema,
  ...targetRequirements,
  authentication_type: httpAuthenticationTypeSchema,
  action: z.enum(['configure', 'replace'])
}).refine((target) => allowedAuthentication(target).includes(target.authentication_type));

export const httpProposals = {
  http_targets: z.array(proposedTarget).max(16).refine((targets) => new Set(targets.map((target) => target.target_id)).size === targets.length)
};

export const httpApprovals = {
  http_targets: z.record(proposedTarget.shape.target_id, approvedHttpTargetSchema).refine((targets) => Object.keys(targets).length <= 16)
};

export const httpLocations = [
  z.tuple([z.literal('body'), z.literal('http_targets'), proposedTarget.shape.target_id, z.enum(['origin', 'authentication_type', 'bearer_token', 'header_tokens', 'token_endpoint', 'client_id', 'client_secret', 'scopes'])]),
  z.tuple([z.literal('body'), z.literal('http_targets'), proposedTarget.shape.target_id, z.literal('header_tokens'), slotSchema])
] as const;

export type ProposedTarget = z.infer<typeof proposedTarget>;
