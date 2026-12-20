import { z } from 'zod';
import { skillSourceDefinitionSchema, skillSourceIdSchema, skillSourceSchema } from './schemas.js';

export const setupIdSchema = z.uuid();
const version = skillSourceSchema.shape.configuration_version;
const proposal = z.discriminatedUnion('action', [
  z.strictObject({ action: z.literal('create'), source: skillSourceDefinitionSchema }),
  z.strictObject({
    action: z.literal('update'), source_id: skillSourceIdSchema,
    expected_configuration_version: version, source: skillSourceDefinitionSchema
  })
]);

export const setupStatusSchema = z.discriminatedUnion('status', [
  z.strictObject({
    setup_id: setupIdSchema, status: z.literal('waiting_for_user'),
    expires_at: z.iso.datetime({ offset: true }), proposal
  }),
  z.strictObject({
    setup_id: setupIdSchema, status: z.literal('saved'),
    source_id: skillSourceIdSchema, configuration_version: version
  }),
  z.strictObject({ setup_id: setupIdSchema, status: z.enum(['cancelled', 'expired', 'changed']) })
]);

export const approveSetupSchema = z.strictObject({ source: skillSourceDefinitionSchema });
export const cancelSetupSchema = z.strictObject({});
export type SetupStatus = z.infer<typeof setupStatusSchema>;
export type ApproveSetup = z.infer<typeof approveSetupSchema>;
