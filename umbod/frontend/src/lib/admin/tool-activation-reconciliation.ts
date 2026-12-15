import type { Capabilities, CapabilityPatch } from './capability-contract';
import { HttpError } from './infrastructure/transport.js';
import { invocationPolicyConflictResponseSchema, type InvocationPolicyConflict } from './invocation-policy.js';

export function decodeInvocationPolicyConflicts(error: unknown): InvocationPolicyConflict[] | undefined {
  if (!(error instanceof HttpError) || error.status !== 409) return undefined;
  const conflict = invocationPolicyConflictResponseSchema.safeParse(error.body);
  return conflict.success ? conflict.data.conflicts : undefined;
}

export function acknowledgesToolSettings(connectorId: string, patch: CapabilityPatch, response: Capabilities<'tools'>): boolean {
  if (response.connector_id !== connectorId || response.tools_status !== 'available') return false;
  const acknowledged = new Map(response.tools.map((tool) => [tool.name, tool]));
  return patch.operations.every((change) => {
    if (!('capability_kind' in change) || change.capability_kind !== 'tool') return false;
    const tool = acknowledged.get(change.capability_key);
    if (!tool) return false;
    return change.operation === 'set_capability_activation'
      ? tool.activation_status === change.activation_status
      : tool.invocation_mode === change.mode && tool.policy_revision > change.expected_revision;
  });
}

export type PresentedSaveFailure = {
  status: number;
  data: Record<string, unknown>;
};

type SaveFailurePresentationOptions<TAuthoritative> = {
  originalError: unknown;
  presentOriginal: (error: unknown) => PresentedSaveFailure;
  loadAuthoritative: () => Promise<TAuthoritative>;
  presentAuthoritative: (response: TAuthoritative) => Record<string, unknown>;
};

export async function presentSaveFailureWithReconciliation<TAuthoritative>(
  options: SaveFailurePresentationOptions<TAuthoritative>
): Promise<PresentedSaveFailure> {
  const original = options.presentOriginal(options.originalError);
  try {
    const response = await options.loadAuthoritative();
    return { status: original.status, data: { ...original.data, ...options.presentAuthoritative(response) } };
  } catch {
    return original;
  }
}
