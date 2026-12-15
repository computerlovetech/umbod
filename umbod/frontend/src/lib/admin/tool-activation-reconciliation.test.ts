import { describe, expect, test } from 'vitest';
import type { Capabilities, CapabilityPatch } from './capability-contract';
import { HttpError } from './infrastructure/transport.js';
import { acknowledgesToolSettings, decodeInvocationPolicyConflicts, presentSaveFailureWithReconciliation } from './tool-activation-reconciliation';

const conflictBody = {
  code: 'invocation_policy_revision_conflict',
  conflicts: [{ tool_id: 'tool-1', expected_revision: 1, current_mode: 'ask', current_revision: 2 }]
};

describe('decodeInvocationPolicyConflicts', () => {
  test('returns policy conflicts from a valid HTTP 409 body', () => {
    expect(decodeInvocationPolicyConflicts(new HttpError(409, 'Conflict', conflictBody))).toEqual(conflictBody.conflicts);
  });

  test('preserves an empty conflict array from a valid HTTP 409 body', () => {
    const error = new HttpError(409, 'Conflict', { ...conflictBody, conflicts: [] });
    expect(decodeInvocationPolicyConflicts(error)).toEqual([]);
  });

  test.each([
    ['a plain object with an HTTP status and body', { status: 409, body: conflictBody }],
    ['a different HTTP status with a valid body', new HttpError(400, 'Bad Request', conflictBody)],
    ['an HTTP 409 with a different error code', new HttpError(409, 'Conflict', { ...conflictBody, code: 'other_conflict' })],
    ['an HTTP 409 with an invalid conflict entry', new HttpError(409, 'Conflict', { ...conflictBody, conflicts: [{ tool_id: 'tool-1' }] })]
  ])('returns undefined for %s', (_description, error) => {
    expect(decodeInvocationPolicyConflicts(error)).toBeUndefined();
  });
});

test('confirms only a matching connector, complete batch, and advanced policy revision', (): void => {
  const request: CapabilityPatch = { operations: [
    { operation: 'set_capability_activation', capability_kind: 'tool', capability_key: 'tool-1', activation_status: 'enabled' },
    { operation: 'set_capability_invocation_policy', capability_kind: 'tool', capability_key: 'tool-1', mode: 'ask', expected_revision: 1 },
    { operation: 'set_capability_activation', capability_kind: 'tool', capability_key: 'tool-2', activation_status: 'disabled' }
  ] };
  const combined = { name: 'tool-1', title: 'Run', description: '', input_schema: {}, output_schema: null, activation_status: 'enabled', invocation_mode: 'ask', policy_revision: 2 } as const;
  const activation = { ...combined, name: 'tool-2', activation_status: 'disabled', invocation_mode: 'direct', policy_revision: 0 } as const;
  const response: Capabilities<'tools'> = {
    connector_kind: 'portable', connector_id: 'connector-1', tools_status: 'available', discovered_at: null,
    tools: [activation, combined, { ...combined, name: 'unchanged' }]
  };
  expect(acknowledgesToolSettings('connector-1', request, response)).toBe(true);
  expect(acknowledgesToolSettings('other-connector', request, response)).toBe(false);
  expect(acknowledgesToolSettings('connector-1', request, { ...response, tools: [combined] })).toBe(false);
  expect(acknowledgesToolSettings('connector-1', request, { ...response, tools: [combined, combined] })).toBe(false);
  expect(acknowledgesToolSettings('connector-1', request, { ...response, tools: [activation, { ...combined, invocation_mode: 'direct' }] })).toBe(false);
  expect(acknowledgesToolSettings('connector-1', request, { ...response, tools: [activation, { ...combined, policy_revision: 1 }] })).toBe(false);
});

const authoritative = { connectorId: 'connector-1', section: 'tools', activations: {}, policies: [] };
const presentedAuthoritative = { snapshot: authoritative };

describe('presentSaveFailureWithReconciliation', () => {
  test('preserves a conflict status and body when the authoritative refetch rejects', async () => {
    const original = { status: 409, data: { status: 'conflict', policyConflicts: [{ tool_id: 'tool-1' }] } };
    const result = await presentSaveFailureWithReconciliation({
      originalError: new Error('conflict'),
      presentOriginal: () => original,
      loadAuthoritative: async () => { throw new Error('unavailable'); },
      presentAuthoritative: () => presentedAuthoritative
    });
    expect(result).toEqual(original);
    expect(result.data).not.toHaveProperty('snapshot');
  });

  test('preserves the presented operational status and body when the authoritative refetch rejects', async () => {
    const original = { status: 502, data: { status: 'failed', message: 'Downstream request failed' } };
    const result = await presentSaveFailureWithReconciliation({
      originalError: new Error('operational'),
      presentOriginal: () => original,
      loadAuthoritative: async () => Promise.reject(new Error('unavailable')),
      presentAuthoritative: () => presentedAuthoritative
    });
    expect(result).toEqual(original);
  });

  test('preserves the original failure when authoritative presentation rejects malformed data', async () => {
    const original = { status: 503, data: { status: 'failed', message: 'Save unavailable' } };
    const result = await presentSaveFailureWithReconciliation({
      originalError: new Error('save unavailable'),
      presentOriginal: () => original,
      loadAuthoritative: async () => ({ malformed: true }),
      presentAuthoritative: () => { throw new Error('malformed authoritative response'); }
    });
    expect(result).toEqual(original);
  });

  test('adds the authoritative snapshot without changing the original presentation', async () => {
    const original = { status: 409, data: { status: 'conflict', policyConflicts: [] } };
    const result = await presentSaveFailureWithReconciliation({
      originalError: new Error('conflict'),
      presentOriginal: () => original,
      loadAuthoritative: async () => authoritative,
      presentAuthoritative: () => presentedAuthoritative
    });
    expect(result).toEqual({ status: 409, data: { ...original.data, ...presentedAuthoritative } });
  });
});
