import { expect, test } from 'vitest';
import { catalogueConnectorId } from './presentation';
import { sharedConnector } from './test-fixtures';

test('connector selection keys include the kind to distinguish identical IDs', (): void => {
  expect(catalogueConnectorId(sharedConnector)).toBe('downstream_mcp:shared');
  expect(catalogueConnectorId({ ...sharedConnector, kind: 'sdk' })).toBe('sdk:shared');
});
