import { describe, expect, test } from 'vitest';
import { CapabilityDescriptionConflictError, capabilityDescriptionResponseSchema, connectorKindSchema, revisionConflictEnvelopeSchema } from './capability-descriptions';

describe('capability description override contract', () => {
  test('restricts connector targets to downstream MCP and managed connectors', (): void => {
    expect(new Set(connectorKindSchema.options)).toEqual(new Set(['downstream_mcp', 'sdk']));
  });

  test('parses discriminated system and overridden resolved states', () => {
    expect(capabilityDescriptionResponseSchema.parse({ connector_kind: 'sdk', connector_id: 'ffde2caa-90a0-4b14-a533-71eff5238487', base_description: 'System text', effective_description: 'System text', override: { state: 'system', revision: 0 } }).override.state).toBe('system');
    expect(capabilityDescriptionResponseSchema.parse({ connector_kind: 'downstream_mcp', connector_id: 'billing', base_description: 'Base', effective_description: 'Custom', override: { state: 'overridden', description: 'Custom', revision: 2 } }).override.state).toBe('overridden');
  });

  test('decodes typed 409 current state', () => {
    const envelope = revisionConflictEnvelopeSchema.parse({ detail: { code: 'capability_description_revision_conflict', current: { connector_kind: 'sdk', connector_id: 'ffde2caa-90a0-4b14-a533-71eff5238487', base_description: 'Base', effective_description: 'New', override: { state: 'overridden', description: 'New', revision: 3 } } } });
    const error = new CapabilityDescriptionConflictError(envelope.detail.current);
    expect(error.current.override.revision).toBe(3);
  });
});
