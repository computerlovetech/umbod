import { vi, type Mock } from 'vitest';
import type { ConnectorPublication } from './connector-publication';

export function publicationChange(): Mock<ConnectorPublication['change']> {
  return vi.fn<ConnectorPublication['change']>((_kind, id, action) => Promise.resolve({
    connector_id: id, publication_status: action === 'publish' ? 'published' : 'unpublished'
  }));
}
