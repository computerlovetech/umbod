import { resolve } from '$app/paths';
import { formText, hasFileInTextField } from '../form-data-text';
import type { ResolvedPathname } from '$app/types';
import { operationFailure, operationRedirect, type BrowserOperation, type BrowserOperations } from './contracts';
import { presentDownstreamMcpActionError } from '#lib/admin/downstream-mcp-errors.js';
import { downstreamMcpConnectorCreateInputSchema, downstreamMcpConnectorMetadataPatchSchema, downstreamMcpConnectorConfigurationInputSchema, type DownstreamMcpConnectorCreateInput } from '#lib/admin/downstream-mcp-connectors.js';
import { capabilityOperations } from './capabilities';
import type { PublicationAction } from '../connector-publication';

function publication(action: PublicationAction): BrowserOperation {
  return async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const id = formText(data, 'connectorId');
    try {
      await api.publication.change('downstream_mcp', id, action);
    } catch (error) {
      return presentActionFailure(error, action === 'publish' ? 'Publication' : 'Unpublication');
    }
    return operationRedirect(location(id));
  };
}

function location(connectorId?: string): ResolvedPathname {
  return connectorId
    ? resolve(`admin/downstream-mcp-connectors?connector=${encodeURIComponent(connectorId)}`)
    : resolve('/admin/(connector-workspace)/downstream-mcp-connectors');
}

function presentActionFailure(error: unknown, action: string) {
  const presented = presentDownstreamMcpActionError(error, action);
  return operationFailure(presented.statusCode, presented.data);
}

function invalidConnector(): ReturnType<typeof operationFailure> {
  return operationFailure(422, { status: 'invalid', message: 'Choose a connector.' });
}

function connectorFields(data: FormData) {
  const submittedPath = formText(data, 'publicPath').trim();
  const publicPath = submittedPath.startsWith('/mcp/proxies/') ? submittedPath : `/mcp/proxies/${submittedPath.replace(/^\/+/, '')}`;
  return {
    display_name: formText(data, 'displayName').trim(),
    tool_name_prefix: formText(data, 'toolNamePrefix').trim(),
    capability_description: formText(data, 'capabilityDescription').trim(),
    endpoint_url: formText(data, 'endpointUrl').trim(),
    public_path: publicPath
  };
}

function createConnectorInput(data: FormData): DownstreamMcpConnectorCreateInput | null {
  const requestedMode = formText(data, 'authMode', 'none');
  if (requestedMode !== 'none' && requestedMode !== 'static_bearer') return null;
  const authMode = requestedMode;
  const { endpoint_url, ...metadata } = connectorFields(data);
  const headerType = formText(data, 'headerType', 'bearer');
  const configuration = authMode === 'static_bearer'
    ? { endpoint_url, auth_mode: 'static_bearer' as const, header_type: headerType, custom_header_name: headerType === 'custom' ? formText(data, 'customHeaderName') : null, bearer_token: formText(data, 'bearerToken') }
    : { endpoint_url, auth_mode: authMode, header_type: null, custom_header_name: null, bearer_token: null };
  const candidate = {
    metadata,
    configuration,
    capability_description_override: { state: 'system' as const }
  };
  const parsed = downstreamMcpConnectorCreateInputSchema.safeParse(candidate);
  return parsed.success ? parsed.data : null;
}

function updateConnectorInput(data: FormData) {
  if (hasFileInTextField(data, 'bearerToken') || data.getAll('authMode').length !== 1) return null;
  const requestedMode = formText(data, 'authMode');
  if (requestedMode !== 'none' && requestedMode !== 'static_bearer') return null;
  const authMode = requestedMode;
  const fields = connectorFields(data);
  const metadata = downstreamMcpConnectorMetadataPatchSchema.safeParse({ display_name: fields.display_name, tool_name_prefix: fields.tool_name_prefix, capability_description: fields.capability_description, public_path: fields.public_path });
  const token = formText(data, 'bearerToken');
  const headerType = formText(data, 'headerType', 'bearer');
  const configuration = downstreamMcpConnectorConfigurationInputSchema.safeParse(authMode === 'static_bearer' ? { endpoint_url: fields.endpoint_url, auth_mode: 'static_bearer', header_type: headerType, custom_header_name: headerType === 'custom' ? formText(data, 'customHeaderName') : null, bearer_token: token || null } : { endpoint_url: fields.endpoint_url, auth_mode: authMode, header_type: null, custom_header_name: null, bearer_token: null });
  return metadata.success && configuration.success ? { metadata: metadata.data, configuration: configuration.data } : null;
}

export const downstreamMcpConnectorsOperations: BrowserOperations = {
  create: async (api, data) => {
    const values = {
      displayName: formText(data, 'displayName').trim(),
      toolNamePrefix: formText(data, 'toolNamePrefix').trim(),
      capabilityDescription: formText(data, 'capabilityDescription').trim(),
      endpointUrl: formText(data, 'endpointUrl').trim(),
      publicPath: connectorFields(data).public_path,
      authMode: formText(data, 'authMode', 'none'),
      headerType: formText(data, 'headerType', 'bearer'),
      customHeaderName: formText(data, 'customHeaderName')
    };
    const input = createConnectorInput(data);
    if (!input) {
      const message = values.publicPath === '/mcp'
        ? 'The shared /mcp endpoint cannot be assigned to one connector. Use a dedicated path such as /mcp/proxies/computerlove-tech; enabled tools can still be published on /mcp.'
        : 'Complete all required fields. The dedicated path must start with /mcp/proxies/ and the downstream endpoint must use HTTPS.';
      return operationFailure(422, { status: 'invalid', mode: 'create', message, values });
    }
    let connector;
    try {
      connector = data.has('mcpSetupId')
        ? await api.downstreamMcpConnectors.create(input, formText(data, 'mcpSetupId'))
        : await api.downstreamMcpConnectors.create(input);
    } catch (error) {
      const presented = presentDownstreamMcpActionError(error, 'Connector creation');
      return operationFailure(presented.statusCode, { ...presented.data, mode: 'create', values });
    }
    return operationRedirect(location(connector.connector_id));
  },
  configure: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const connectorId = formText(data, 'connectorId');
    const input = updateConnectorInput(data);
    if (!input) return operationFailure(422, { status: 'invalid', message: 'Check the configuration values.' });
    try {
      await api.downstreamMcpConnectors.patchMetadata(connectorId, input.metadata);
    } catch (error) {
      return presentActionFailure(error, 'Metadata was not saved. Configuration was not changed.');
    }
    try {
      await api.configuration.downstream_mcp.replace(connectorId, input.configuration);
    } catch (error) {
      return presentActionFailure(error, 'Metadata was saved, but configuration failed. Review the preserved values and try again.');
    }
    return operationRedirect(location(connectorId));
  },
  refresh: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const id = formText(data, 'connectorId');
    let connector;
    try { connector = await api.downstreamMcpConnectors.discover(id); } catch (error) { return presentActionFailure(error, 'Discovery'); }
    if (connector.health.status === 'unhealthy') return operationFailure(422, { status: 'unhealthy', message: connector.health.reason ?? 'Discovery completed but the downstream server is unhealthy.' });
    return operationRedirect(location(id));
  },
  publish: publication('publish'),
  unpublish: publication('unpublish'),
  ...capabilityOperations('downstream_mcp'),
  delete: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const id = formText(data, 'connectorId');
    let nextConnectorId: string | undefined;
    try {
      await api.downstreamMcpConnectors.delete(id);
      nextConnectorId = (await api.inventory.listKind('downstream_mcp')).connectors[0]?.connector_id;
    } catch (error) { return presentActionFailure(error, 'Deletion'); }
    return operationRedirect(location(nextConnectorId));
  }
};
