import { z } from 'zod';
import { formText } from '../form-data-text';
import { operationFailure, type BrowserOperation, type BrowserOperations, type OperationFailure } from './contracts';
import { capabilityPatchSchema, policyOperations, type Capabilities, type CapabilityPatch } from '../capability-contract';
import { CapabilitySnapshot } from '../capability-views';
import { presentDownstreamMcpActionError } from '../downstream-mcp-errors';
import { isOperationalError } from '../infrastructure/transport';
import { invocationPolicyDrafts } from '../invocation-policy';
import { acknowledgesToolSettings, decodeInvocationPolicyConflicts, presentSaveFailureWithReconciliation, type PresentedSaveFailure } from '../tool-activation-reconciliation';

type Kind = 'native' | 'downstream_mcp';
type Section = 'tools' | 'prompts' | 'resources';
type Operation = CapabilityPatch['operations'][number];
type Activation = Extract<Operation, { operation: 'set_capability_activation' }>;
const labels = { tools: 'Tool', prompts: 'Prompt', resources: 'Resource' };

function json(data: FormData, field: string): unknown {
  try { return JSON.parse(formText(data, field)); } catch { return undefined; }
}

const activationStatus = z.enum(['enabled', 'disabled']);
const id = z.string().min(1);
const drafts = {
  tools: z.array(z.strictObject({ operationName: id, activationStatus }).transform(({ operationName, activationStatus }) => ({
    capability_kind: 'tool', capability_key: operationName, activation_status: activationStatus
  }))),
  prompts: z.array(z.strictObject({ promptId: id, activationStatus }).transform(({ promptId, activationStatus }) => ({
    capability_kind: 'prompt', capability_key: promptId, activation_status: activationStatus
  }))),
  resources: z.array(z.strictObject({ resourceId: id, kind: z.enum(['resource', 'resource_template']), activationStatus })
    .transform(({ resourceId, kind, activationStatus }) => ({
      capability_kind: kind, capability_key: resourceId, activation_status: activationStatus
    })))
};

function changes(section: Section, data: FormData): CapabilityPatch | undefined {
  const value = json(data, draftFields[section]);
  const items = drafts[section].safeParse(value).data;
  if (!items) return;
  const operations: unknown[] = items.map((item) => ({ operation: 'set_capability_activation', ...item }));
  if (section === 'tools') {
    const policies = invocationPolicyDrafts.safeParse(json(data, 'invocationPolicies')).data;
    if (!policies) return;
    operations.push(...policyOperations(policies));
  }
  return capabilityPatchSchema.safeParse({ operations }).data;
}

const draftFields = { tools: 'toolActivations', prompts: 'promptActivations', resources: 'resourceActivations' };

function failure(kind: Kind, section: Section, connectorId: string, error: unknown): PresentedSaveFailure {
  const policyConflicts = section === 'tools' ? decodeInvocationPolicyConflicts(error) : undefined;
  if (policyConflicts) return {
    status: 409, data: { status: 'conflict', connectorId, message: 'Invocation policies changed by another administrator.', policyConflicts }
  };
  if (!isOperationalError(error)) throw error;
  if (kind === 'native') return {
    status: 503, data: { status: 'failed', connectorId, errorMessage: `${labels[section]} changes could not be saved.` }
  };
  const presented = presentDownstreamMcpActionError(error, labels[section] + ' activation');
  return { status: presented.statusCode, data: { ...presented.data, connectorId } };
}

function activationConfirmed(response: Capabilities, change: Activation): boolean {
  const { capability_kind, capability_key, activation_status } = change;
  if (capability_kind === 'prompt') return response.prompts?.find(({ name }) => name === capability_key)?.activation_status === activation_status;
  return response.resources?.find(({ kind, uri }) => kind === capability_kind && uri === capability_key)?.activation_status === activation_status;
}

function saved(connectorId: string, response: Capabilities, patch: CapabilityPatch): Record<string, unknown> | OperationFailure {
  const confirmed = hasTools(response)
    ? acknowledgesToolSettings(connectorId, patch, response)
    : patch.operations.every((op) => op.operation === 'set_capability_activation' && activationConfirmed(response, op));
  if (!confirmed) {
    return operationFailure(503, { status: 'failed', connectorId, message: 'Could not confirm capability changes.' });
  }
  return { status: 'saved', connectorId, snapshot: CapabilitySnapshot.from(response) };
}

function hasTools(response: Capabilities): response is Capabilities<'tools'> {
  return response.tools !== undefined;
}

function save(kind: Kind, section: Section): BrowserOperation {
  return async (api, data) => {
    const connectorId = formText(data, 'connectorId');
    const patch = changes(section, data);
    if (!connectorId || !patch) return operationFailure(422, { status: 'invalid', message: labels[section] + ' changes are invalid.' });
    if (kind === 'downstream_mcp') {
      try { await api.downstreamMcpConnectors.requireShared(connectorId); }
      catch (error) {
        const original = failure(kind, section, connectorId, error);
        return operationFailure(original.status, original.data);
      }
    }
    try {
      return saved(connectorId, await api.capabilities.patch(kind, connectorId, patch, [section]), patch);
    } catch (error) {
      const presented = await presentSaveFailureWithReconciliation({
        originalError: error,
        presentOriginal: () => failure(kind, section, connectorId, error),
        loadAuthoritative: () => api.capabilities.get(kind, connectorId, [section]),
        presentAuthoritative: (response) => ({ snapshot: CapabilitySnapshot.from(response) })
      });
      return operationFailure(presented.status, presented.data);
    }
  };
}

export function capabilityOperations(kind: Kind): BrowserOperations {
  return {
    saveToolActivations: save(kind, 'tools'),
    savePromptActivations: save(kind, 'prompts'),
    saveResourceActivations: save(kind, 'resources')
  };
}
