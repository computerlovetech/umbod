import type { Reference, Review } from './domain/review.js';

export const reference: Reference = {
  interactionId: '4a688e65-d0cd-4428-8082-7269a3e57a75',
  mechanism: 'browser_review'
};

export function pending(): Review {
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

export function completed(): Review {
  return {
    ...pending(), status: 'completed', mutation: 'completed', next_action: 'none',
    receipt: { connector: { connector_kind: 'downstream_mcp', connector_id: 'calendar' }, deleted: true }
  };
}
