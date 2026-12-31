import { z } from 'zod';

const nonblankText = z.string().refine((value: string): boolean => value.trim().length > 0);
export const capabilityRefSchema = z.strictObject({
  connector_id: nonblankText,
  capability_kind: z.enum(['tool', 'resource', 'resource_template', 'prompt']),
  capability_key: nonblankText
});
export type CapabilityRef = z.infer<typeof capabilityRefSchema>;

export type PermissionCapabilityRef = {
  connectorId: string;
  kind: CapabilityRef['capability_kind'];
  key: string;
};

export function fromWireCapability(ref: CapabilityRef): PermissionCapabilityRef {
  return { connectorId: ref.connector_id, kind: ref.capability_kind, key: ref.capability_key };
}

export function toWireCapability(ref: PermissionCapabilityRef): CapabilityRef {
  return { connector_id: ref.connectorId, capability_kind: ref.kind, capability_key: ref.key };
}
