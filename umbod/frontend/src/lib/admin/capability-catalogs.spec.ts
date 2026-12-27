import { expect, test } from 'vitest';
import { mapResourceCatalog } from './capability-catalogs';
import { CapabilitySnapshot } from './capability-views';

test('preserves distinct activation identities for a resource and template sharing a URI', (): void => {
  const resource = { name: 'Guide', description: 'Read guide', uri: 'kb://guide' };
  const resources = [
    { ...resource, kind: 'resource' as const, activation_status: 'enabled' as const },
    { ...resource, kind: 'resource_template' as const, activation_status: 'disabled' as const }
  ];
  expect(mapResourceCatalog(resources).resources).toMatchObject([
    { kind: 'resource', uri: 'kb://guide', activationStatus: 'enabled' },
    { kind: 'resource_template', uriTemplate: 'kb://guide', activationStatus: 'disabled' }
  ]);
  const snapshot = CapabilitySnapshot.from({ connector_kind: 'downstream_mcp', connector_id: 'guide', resources });
  expect(snapshot.activations).toEqual({ 'resource:kb://guide': 'enabled', 'resource_template:kb://guide': 'disabled' });
  expect(CapabilitySnapshot.read(snapshot, 'other', 'resources')).toBeUndefined();
  expect(CapabilitySnapshot.read(snapshot, 'guide', 'prompts')).toBeUndefined();
});
