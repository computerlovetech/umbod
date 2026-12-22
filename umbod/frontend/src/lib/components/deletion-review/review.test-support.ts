import type { Reference, Review } from './domain/review.js';

export const reference: Reference = {
  interactionId: '4a688e65-d0cd-4428-8082-7269a3e57a75',
  operation: 'delete_connector',
  mechanism: 'browser_review'
};

export function pending(): Extract<Review, { operation: 'delete_connector' }> {
  return {
    interaction_id: reference.interactionId,
    operation: 'delete_connector',
    mechanism: reference.mechanism,
    status: 'pending',
    expires_at: new Date(Date.now() + 300_000).toISOString(),
    target: {
      connector_kind: 'downstream_mcp', connector_id: 'calendar',
      display_name: '<img src=x>', personal: true, published: true
    },
    consequences: ['Remove all personal connections.', 'Delete saved credentials.'],
    mutation: 'not_started',
    next_action: 'await_decision',
    receipt: undefined
  };
}

export function groupReview(group_id: string, label: string, revision: number): Extract<Review, { operation: 'delete_group' }> {
  return {
    ...pending(), operation: 'delete_group', target: { group_id, label, revision },
    consequences: ['Permanently remove the Umbod group and its exposure overrides.'], receipt: null
  };
}

export function namespaceReview(namespace_id: string, name: string, revision: number, root_revision: number): Extract<Review, { operation: 'delete_namespace' }> {
  return {
    ...pending(), operation: 'delete_namespace', target: { namespace_id, name, revision, root_revision },
    consequences: ['Permanently remove the root, description and all group grants.'], receipt: null
  };
}

export function sourceReview(source_id: string, name: string): Extract<Review, { operation: 'delete_skill_source' }> {
  return {
    ...pending(), operation: 'delete_skill_source',
    target: { source_id, name, configuration_version: 1, publication_version: 0, pending: crypto.randomUUID(), grant_count: 2 },
    consequences: ['Permanently remove the configuration, pending preview, published snapshot and skill grants.'], receipt: null
  };
}

export function completed(): Extract<Review, { operation: 'delete_connector' }> {
  return {
    ...pending(), status: 'completed', mutation: 'completed', next_action: 'none',
    receipt: { connector: { connector_kind: 'downstream_mcp', connector_id: 'calendar' }, deleted: true }
  };
}
