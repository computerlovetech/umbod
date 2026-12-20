import { AdminApi } from './infrastructure/admin-api';
import { browserTransport } from './infrastructure/transport';
import { browserRequest } from './infrastructure/browser-request';
import type { PromptCatalog, ResourceCatalog } from './capability-catalogs';
import { loadCatalogs } from './capability-views';
import type { InvocationPolicyTool } from './invocation-policy';
import { mapConnectorTools, type ConnectorDetailReadyPageData } from './connectors';

export type ConnectorDetailBundle = {
  detail: ConnectorDetailReadyPageData;
  promptCatalog: PromptCatalog;
  resourceCatalog: ResourceCatalog;
  invocationPolicies?: InvocationPolicyTool[];
};

export class ConnectorDetailsBrowserRoute {
  constructor(private readonly request: typeof fetch = globalThis.fetch) {}
  async get(connectorId: string, signal?: AbortSignal): Promise<ConnectorDetailBundle> {
    const transport = browserTransport({ fetch: this.request });
    const api = new AdminApi({ request: (options) => transport.request({ ...options, signal }) });
    return browserRequest(() => loadNativeDetail(api, connectorId));
  }
}

export async function loadNativeDetail(api: AdminApi, id: string): Promise<ConnectorDetailBundle> {
  const { catalog, ...views } = await loadCatalogs(api.capabilities, 'native', id);
  return {
    detail: mapConnectorTools(id, catalog.tools),
    ...views
  };
}
