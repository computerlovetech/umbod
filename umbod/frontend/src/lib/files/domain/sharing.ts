import { z } from 'zod';
import { inheritanceSchema, nodeIdSchema, nodeVisibilitySchema } from './schemas';

export const sharingRevisionSchema = z.string().regex(/^[\x21\x23-\x2b\x2d-\x7e]+$/);
const sharingPermissionSchema = z.enum(['discover', 'read', 'write', 'delete', 'share']);
const groupIdSchema = z.string().min(1);
const permissionsSchema = z.array(sharingPermissionSchema).nonempty().refine((values) => new Set(values).size === values.length);
const targetKindSchema = z.string().max(64).regex(/^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$/);
const managedKindSchema = targetKindSchema.refine((kind) => kind !== 'group');
const managedTargetSchema = z.strictObject({ kind: managedKindSchema, target_id: z.string().regex(/^[0-9a-f]{32}$/) });
export const sharingRecipientTypeSchema = z.enum(['group', 'user', 'managed']);
const group = z.strictObject({ type: z.literal('group'), group_id: groupIdSchema });
const user = z.strictObject({ type: z.literal('user'), user_id: z.string().min(1) });
const managed = z.strictObject({ type: z.literal('managed'), target: managedTargetSchema });
const sharingRecipientTargetSchema = z.discriminatedUnion('type', [group, user, managed]);
const blockedRecipientSchema = z.discriminatedUnion('type', [
  group, user, managed.extend({ target: managedTargetSchema.extend({ kind: targetKindSchema }) })
]);
type RecipientTarget = z.infer<typeof sharingRecipientTargetSchema>;
export const sharingRecipientSchema = z.discriminatedUnion('type', [
  group.extend({ label: z.string() }),
  user.extend({ label: z.string() }),
  managed.extend({ label: z.string().regex(/\S/) })
]);

export function recipientId(recipient: RecipientTarget): string {
  switch (recipient.type) {
    case 'group': return recipient.group_id;
    case 'user': return recipient.user_id;
    case 'managed': return `${recipient.target.kind}:${recipient.target.target_id}`;
  }
}

export function recipientKey(recipient: RecipientTarget): string {
  return `${recipient.type}:${recipientId(recipient)}`;
}

function uniqueRecipients(recipients: RecipientTarget[]): boolean {
  return new Set(recipients.map(recipientKey)).size === recipients.length;
}

const grantFields = { permissions: permissionsSchema, recursive: z.boolean() };
const outboundGrantSchema = z.strictObject({ recipient: sharingRecipientTargetSchema, ...grantFields });
const inboundGrantSchema = z.strictObject({ recipient: sharingRecipientSchema, ...grantFields });
export const replaceAccessSchema = z.strictObject({ grants: z.array(outboundGrantSchema) })
  .refine(({ grants }) => uniqueRecipients(grants.map(({ recipient }) => recipient)));
export const setInheritanceSchema = z.strictObject({ inheritance: inheritanceSchema });
export type SetInheritance = z.infer<typeof setInheritanceSchema>;
export const nodeAccessSchema = z.strictObject({
  inheritance: inheritanceSchema.nullable(),
  can_edit_inheritance: z.boolean(),
  node_id: nodeIdSchema,
  revision: sharingRevisionSchema,
  managed_kinds: z.array(managedKindSchema).refine((kinds) => kinds.every((kind, index) => !index || kinds[index - 1] < kind)),
  grants: z.array(inboundGrantSchema),
  blocked_recipients: z.array(blockedRecipientSchema)
}).refine(({ grants, blocked_recipients, managed_kinds }) =>
  uniqueRecipients([...blocked_recipients, ...grants.map(({ recipient }) => recipient)])
  && grants.every(({ recipient }) => recipient.type !== 'managed' || managed_kinds.includes(recipient.target.kind)));
export const nodeAccessWriteSchema = nodeAccessSchema.safeExtend({ visible_to: nodeVisibilitySchema });
export const savedAccessSchema = nodeAccessWriteSchema.transform(({ node_id, revision, grants, blocked_recipients, inheritance, can_edit_inheritance, managed_kinds }) =>
  ({ node_id, revision, grants, blocked_recipients, inheritance, can_edit_inheritance, managed_kinds }));
export type NodeAccessWrite = z.infer<typeof nodeAccessWriteSchema>;
export type SharingRecipientType = z.infer<typeof sharingRecipientTypeSchema>;
const sharingRecipientSearchQuerySchema = z.string().trim().min(1).max(200);
export const sharingRecipientSearchSchema = z.strictObject({ query: sharingRecipientSearchQuerySchema, recipient_type: sharingRecipientTypeSchema.optional() });
export const sharingRecipientSearchResultSchema = z.strictObject({ recipients: z.array(sharingRecipientSchema).refine(uniqueRecipients), has_more: z.boolean() });
export type SharingRecipient = z.infer<typeof sharingRecipientSchema>;
export type SharingRecipientSearchResult = z.infer<typeof sharingRecipientSearchResultSchema>;
export type SharingPermission = z.infer<typeof sharingPermissionSchema>;
export type NodeAccess = z.infer<typeof nodeAccessSchema>;
export type ReplaceAccess = z.infer<typeof replaceAccessSchema>;

export const sharingPermissions: ReadonlyArray<{ readonly value: SharingPermission; readonly label: string }> = [
  { value: 'discover', label: 'Discover' }, { value: 'read', label: 'Read' }, { value: 'write', label: 'Write' },
  { value: 'delete', label: 'Delete' }, { value: 'share', label: 'Manage sharing' }
];
