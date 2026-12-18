import { AdminApi } from './infrastructure/admin-api';
import { browserTransport, HttpError, SchemaValidationError } from './infrastructure/transport';
import { browserRequest } from './infrastructure/browser-request';
import type { PromptCatalog, ResourceCatalog } from './capability-catalogs';
import { loadCatalogs } from './capability-views';
import type { InvocationPolicyTool } from './invocation-policy';
import { mapConnectorConfigurationApiResponse, mapConnectorTools, type ConnectorConfigurationField, type ConnectorDetailReadyPageData } from './connectors';

export type ConnectorDetailBundle = {
  detail: ConnectorDetailReadyPageData;
  configurationFields?: ConnectorConfigurationField[];
  configurationRevision?: string;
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

async function nativeSettings(api: AdminApi, id: string): Promise<Pick<ConnectorDetailBundle, 'configurationFields' | 'configurationRevision'>> {
  try {
    const settings = await api.configuration.native.get(id);
    return {
      configurationFields: mapConnectorConfigurationApiResponse(settings).fields,
      configurationRevision: settings.revision
    };
  } catch (error) {
    if (error instanceof SchemaValidationError && error.direction === 'inbound') return {};
    if (error instanceof HttpError && error.status === 409) return {};
    throw error;
  }
}

export async function loadNativeDetail(api: AdminApi, id: string): Promise<ConnectorDetailBundle> {
  const [{ catalog, ...views }, configuration] = await Promise.all([
    loadCatalogs(api.capabilities, 'native', id), nativeSettings(api, id)
  ]);
  return {
    detail: mapConnectorTools(id, catalog.tools),
    ...configuration,
    ...views
  };
}
