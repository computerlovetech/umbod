import { describe, expect, test } from 'vitest';
import { CapabilityDescriptionConflictError, capabilityDescriptionResponseSchema, revisionConflictEnvelopeSchema } from './capability-descriptions';

describe('capability description override contract', () => {
  test('parses discriminated system and overridden resolved states', () => {
    expect(capabilityDescriptionResponseSchema.parse({ connector_kind: 'native', connector_id: 'slack', base_description: 'System text', effective_description: 'System text', override: { state: 'system', revision: 0 } }).override.state).toBe('system');
    expect(capabilityDescriptionResponseSchema.parse({ connector_kind: 'downstream_mcp', connector_id: 'billing', base_description: 'Base', effective_description: 'Custom', override: { state: 'overridden', description: 'Custom', revision: 2 } }).override.state).toBe('overridden');
  });

  test('decodes typed 409 current state', () => {
    const envelope = revisionConflictEnvelopeSchema.parse({ detail: { code: 'capability_description_revision_conflict', current: { connector_kind: 'native', connector_id: 'slack', base_description: 'Base', effective_description: 'New', override: { state: 'overridden', description: 'New', revision: 3 } } } });
    const error = new CapabilityDescriptionConflictError(envelope.detail.current);
    expect(error.current.override.revision).toBe(3);
  });
});
