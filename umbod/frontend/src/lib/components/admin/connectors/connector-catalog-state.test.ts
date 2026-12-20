import { expect, test, vi, type Mock } from 'vitest';
import type { ConnectorConfigurationPageData } from '#lib/admin/connectors.js';
import { AuthenticationRequiredError } from '#lib/admin/infrastructure/transport.js';
import { ConnectorCatalogState } from './connector-catalog-state.svelte';

type Dependencies = ConstructorParameters<typeof ConnectorCatalogState>[0];

function catalog(): {
  state: ConnectorCatalogState;
  loadConfiguration: Mock<Dependencies['loadConfiguration']>;
} {
  const loadConfiguration = vi.fn<(id: string, signal: AbortSignal) => Promise<ConnectorConfigurationPageData>>();
  const state = new ConnectorCatalogState({ loadConfiguration, clearFeedback: vi.fn() });
  return { state, loadConfiguration };
}

test.each([true, false])('superseded settings cannot clear a newer request (rejection: %s)', async (reject): Promise<void> => {
  const { state, loadConfiguration } = catalog();
  const first = Promise.withResolvers<ConnectorConfigurationPageData>();
  const next = Promise.withResolvers<ConnectorConfigurationPageData>();
  loadConfiguration.mockReturnValueOnce(first.promise).mockReturnValueOnce(next.promise);
  const obsolete = state.showConfigure('a');
  await state.showConfigure('a');
  expect(loadConfiguration).toHaveBeenCalledOnce();
  state.navigating('b');
  expect(loadConfiguration.mock.calls[0][1].aborted).toBe(true);
  expect(state.open).toBe(false);
  const current = state.showConfigure('b');
  if (reject) first.reject(new AuthenticationRequiredError());
  else first.resolve({ status: 'ready', connector: { id: 'a', name: 'A', configurationRevision: 'old' }, fields: [], errorMessage: null });
  await obsolete;
  expect(state.loading).toBe(true);
  expect(state.selectedConnectorId).toBe('b');
  state.close();
  next.resolve({ status: 'failed', message: 'Not available' });
  await current;
  expect(state.open).toBe(false);
  expect(state.selectedConnectorId).toBeUndefined();
});
