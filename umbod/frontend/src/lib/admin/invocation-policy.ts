import { z } from 'zod';

export const invocationPolicyModeSchema = z.enum(['direct', 'ask']);
export const invocationPolicyDrafts = z.array(z.strictObject({
  tool_id: z.string().min(1),
  mode: invocationPolicyModeSchema,
  expected_revision: z.number().int().nonnegative()
}));
export const invocationPolicyConflictSchema = z.object({
  tool_id: z.string().min(1),
  expected_revision: z.number().int().nonnegative(),
  current_mode: invocationPolicyModeSchema,
  current_revision: z.number().int().nonnegative()
});
export const invocationPolicyConflictResponseSchema = z.object({
  code: z.literal('invocation_policy_revision_conflict'),
  conflicts: z.array(invocationPolicyConflictSchema)
});

export type InvocationPolicyConflict = z.infer<typeof invocationPolicyConflictSchema>;
export type InvocationPolicyMode = z.infer<typeof invocationPolicyModeSchema>;
export type InvocationPolicyTool = { tool_id: string; mode: InvocationPolicyMode; revision: number };
export type InvocationPolicyChanges = z.infer<typeof invocationPolicyDrafts>;
