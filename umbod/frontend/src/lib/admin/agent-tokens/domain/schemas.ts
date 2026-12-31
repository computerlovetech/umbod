import { z } from 'zod';

const nonblankText = z.string().refine((value: string): boolean => value.trim().length > 0);
const expiration = z.iso.datetime({ offset: true }).nullable();
const futureExpiration = expiration.refine((value): boolean => value === null || Date.parse(value) > Date.now());
export const agentIdSchema = z.string().length(32).regex(/^[0-9a-f]+$/);

const membership = z.strictObject({ group_id: nonblankText, instance_id: nonblankText });

function distinctGroups(groups: AgentMembership[]): boolean {
  return new Set(groups.map((group) => group.group_id)).size === groups.length;
}

export function sameMembership(left: AgentMembership, right: AgentMembership): boolean {
  return left.group_id === right.group_id && left.instance_id === right.instance_id;
}

const memberships = z.array(membership).refine(distinctGroups);

export const agentTokenMetadataSchema = z.strictObject({
  agent_id: agentIdSchema,
  display_name: nonblankText,
  memberships,
  stale_memberships: memberships,
  revision: z.int().positive(),
  credential_id: agentIdSchema,
  expires_at: expiration,
  status: z.enum(['active', 'expired', 'revoked'])
}).refine((agent): boolean => agent.stale_memberships.every((stale) =>
  agent.memberships.some((group) => sameMembership(group, stale))
));

export const agentTokenListSchema = z.array(agentTokenMetadataSchema).refine((agents): boolean =>
  new Set(agents.map((agent) => agent.agent_id)).size === agents.length
);
const identityFields = { display_name: z.string().trim().min(1), memberships };
export const createAgentTokenSchema = z.strictObject({ ...identityFields, expires_at: futureExpiration });
export const updateAgentSchema = z.strictObject({ ...identityFields, expected_revision: z.int().positive() });
export const rotateAgentTokenSchema = z.strictObject({ expires_at: futureExpiration });
export const issuedAgentTokenSchema = z.strictObject({
  metadata: agentTokenMetadataSchema,
  token: nonblankText
});

export type AgentMembership = z.infer<typeof membership>;
export type AgentTokenMetadata = z.infer<typeof agentTokenMetadataSchema>;
export type CreateAgentTokenInput = z.infer<typeof createAgentTokenSchema>;
export type UpdateAgentInput = z.infer<typeof updateAgentSchema>;
export type RotateAgentTokenInput = z.infer<typeof rotateAgentTokenSchema>;
export type IssuedAgentToken = z.infer<typeof issuedAgentTokenSchema>;
