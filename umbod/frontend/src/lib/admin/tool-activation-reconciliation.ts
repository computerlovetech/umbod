import type { ConnectorToolActivationBatchRequest, ConnectorToolActivationBatchResponse } from './connectors.js';
import type { ToolActivationChange } from './tool-activation-capability.js';
import { HttpError } from './infrastructure/transport.js';
import { invocationPolicyConflictResponseSchema, type InvocationPolicyConflict } from './invocation-policy.js';

export function decodeInvocationPolicyConflicts(error: unknown): InvocationPolicyConflict[] | undefined {
  if (!(error instanceof HttpError) || error.status !== 409) return undefined;
  const conflict = invocationPolicyConflictResponseSchema.safeParse(error.body);
  return conflict.success ? conflict.data.conflicts : undefined;
}

export function toolSettingsRequest(changes: Iterable<ToolActivationChange>): ConnectorToolActivationBatchRequest {
  return { tools: Array.from(changes, ({ toolId, activationStatus, invocationMode, expectedPolicyRevision }) => ({
    tool_id: toolId, activation_status: activationStatus, invocation_mode: invocationMode, expected_policy_revision: expectedPolicyRevision
  })) };
}

export function acknowledgesToolSettings(
  connectorId: string,
  request: ConnectorToolActivationBatchRequest,
  response: ConnectorToolActivationBatchResponse
): boolean {
  if (response.connector_id !== connectorId || response.tools.length !== request.tools.length) return false;
  const acknowledged = new Map(response.tools.map((tool) => [tool.tool_id, tool]));
  return request.tools.every((change) => {
    const tool = acknowledged.get(change.tool_id);
    return tool && (change.activation_status === undefined || tool.activation_status === change.activation_status) &&
      (change.invocation_mode === undefined || (tool.invocation_mode === change.invocation_mode &&
        change.expected_policy_revision !== undefined && tool.policy_revision > change.expected_policy_revision));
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
