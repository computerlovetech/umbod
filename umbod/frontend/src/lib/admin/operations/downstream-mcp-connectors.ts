import { resolve } from '$app/paths';
import { formText, hasFileInTextField } from '../form-data-text';
import type { ResolvedPathname } from '$app/types';
import { operationFailure, operationRedirect, type BrowserOperations } from './contracts';
import { presentDownstreamMcpActionError } from '#lib/admin/downstream-mcp-errors.js';
import { downstreamMcpConnectorCreateInputSchema, downstreamMcpConnectorMetadataPatchSchema, downstreamMcpConnectorConfigurationInputSchema, downstreamMcpToolActivationBatchRequestSchema, type DownstreamMcpConnectorCreateInput } from '#lib/admin/downstream-mcp-connectors.js';
import { invocationPolicyBatchUpdateRequestSchema } from '#lib/admin/invocation-policy.js';
import { promptActivationBatchRequestSchema, resourceActivationBatchRequestSchema } from '#lib/admin/capability-catalogs.js';

import { acknowledgesToolSettings, decodeInvocationPolicyConflicts, presentSaveFailureWithReconciliation, toolSettingsRequest } from '#lib/admin/tool-activation-reconciliation.js';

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
  if (hasFileInTextField(data, 'bearerToken')) return null;
  const requestedMode = formText(data, 'authMode', 'none');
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
      await api.downstreamMcpConnectors.putConfiguration(connectorId, input.configuration);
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
  publish: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const id = formText(data, 'connectorId');
    try { await api.downstreamMcpConnectors.publish(id); } catch (error) { return presentActionFailure(error, 'Publication'); }
    return operationRedirect(location(id));
  },
  unpublish: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const id = formText(data, 'connectorId');
    try { await api.downstreamMcpConnectors.unpublish(id); } catch (error) { return presentActionFailure(error, 'Unpublication'); }
    return operationRedirect(location(id));
  },
  saveToolActivations: async (api, data) => {
    const connectorId = formText(data, 'connectorId');
    let candidate: unknown;
    try { candidate = JSON.parse(formText(data, 'toolActivations')); }
    catch { return operationFailure(422, { status: 'invalid', message: 'Tool activation changes are invalid.' }); }
    const activationTools = typeof candidate === 'object' && candidate !== null && 'tools' in candidate && Array.isArray(candidate.tools) ? candidate.tools : [];
    const parsed = activationTools.length > 0 ? downstreamMcpToolActivationBatchRequestSchema.safeParse(candidate) : null;
    let policyCandidate: unknown;
    try { policyCandidate = JSON.parse(formText(data, 'invocationPolicies')); }
    catch { return operationFailure(422, { status: 'invalid', message: 'Invocation policy changes are invalid.' }); }
    const policyTools = typeof policyCandidate === 'object' && policyCandidate !== null && 'tools' in policyCandidate && Array.isArray(policyCandidate.tools) ? policyCandidate.tools : [];
    const policies = policyTools.length > 0 ? invocationPolicyBatchUpdateRequestSchema.safeParse(policyCandidate) : null;
    if (!connectorId || (parsed && !parsed.success) || (policies && !policies.success) || (!parsed && !policies)) return operationFailure(422, { status: 'invalid', message: 'Tool changes are invalid.' });
    try {
      const changes = new Map<string, { toolId: string; activationStatus?: 'enabled' | 'disabled'; invocationMode?: 'direct' | 'ask'; expectedPolicyRevision?: number }>();
      parsed?.data.tools.forEach((tool) => changes.set(tool.tool_id, { toolId: tool.tool_id, activationStatus: tool.activation_status }));
      policies?.data.tools.forEach((tool) => changes.set(tool.tool_id, { ...changes.get(tool.tool_id), toolId: tool.tool_id, invocationMode: tool.mode, expectedPolicyRevision: tool.expected_revision }));
      const submitted = [...changes.values()];
      const response = await api.downstreamMcpConnectors.saveActivations(connectorId, submitted);
      if (!acknowledgesToolSettings(connectorId, toolSettingsRequest(submitted), response)) {
        return operationFailure(503, { status: 'failed', connectorId, message: 'Could not confirm tool changes.' });
      }
      const activationToolIds = new Set(parsed?.data.tools.map((tool) => tool.tool_id) ?? []);
      const policyToolIds = new Set(policies?.data.tools.map((tool) => tool.tool_id) ?? []);
      const activationResponse = { ...response, tools: response.tools.filter((tool) => activationToolIds.has(tool.tool_id)) };
      const policyResponse = { connector_kind: 'downstream_mcp' as const, connector_id: connectorId, tools: response.tools.filter((tool) => policyToolIds.has(tool.tool_id)).map((tool) => ({ tool_id: tool.tool_id, mode: tool.invocation_mode, revision: tool.policy_revision })) };
      return { activationResponse, policyResponse };
    } catch (error) {
      const policyConflicts = decodeInvocationPolicyConflicts(error);
      const presented = await presentSaveFailureWithReconciliation({
        originalError: error,
        presentOriginal: (originalError) => {
          if (policyConflicts !== undefined) {
            return { status: 409, data: { status: 'conflict' as const, connectorId, message: 'Invocation policies changed by another administrator.', policyConflicts } };
          }
          const failure = presentActionFailure(originalError, 'Tool activation');
          return { status: failure.status, data: { ...failure.data, connectorId } };
        },
        loadAuthoritative: () => api.downstreamMcpConnectors.listActivations(connectorId),
        presentAuthoritative: (authoritativeActivationResponse) => ({
          authoritativeActivationResponse,
          authoritativePolicyResponse: { connector_kind: 'downstream_mcp' as const, connector_id: authoritativeActivationResponse.connector_id, tools: authoritativeActivationResponse.tools.map((tool) => ({ tool_id: tool.tool_id, mode: tool.invocation_mode, revision: tool.policy_revision })) }
        })
      });
      return operationFailure(presented.status, presented.data);
    }
  },
  savePromptActivations: async (api, data) => {
    const connectorId = formText(data, 'connectorId');
    let candidate: unknown;
    try { candidate = JSON.parse(formText(data, 'promptActivations')); }
    catch { return operationFailure(422, { status: 'invalid', message: 'Prompt activation changes are invalid.' }); }
    const prompts = Array.isArray(candidate) ? candidate : [];
    const parsed = promptActivationBatchRequestSchema.safeParse({ prompts });
    if (!connectorId || !parsed.success) return operationFailure(422, { status: 'invalid', message: 'Prompt activation changes are invalid.' });
    try {
      const activationResponse = await api.downstreamMcpConnectors.savePromptActivations(connectorId, parsed.data);
      return { activationResponse };
    } catch (error) {
      const failure = presentActionFailure(error, 'Prompt activation');
      const presented = await presentSaveFailureWithReconciliation({
        originalError: error,
        presentOriginal: () => ({ status: failure.status, data: { ...failure.data, connectorId } }),
        loadAuthoritative: () => api.downstreamMcpConnectors.prompts(connectorId),
        presentAuthoritative: (catalog) => ({
          authoritativePromptResponse: {
            connector_id: connectorId,
            prompts: catalog.prompts.map((prompt) => ({ prompt_id: prompt.name, activation_status: prompt.activation_status }))
          }
        })
      });
      return operationFailure(presented.status, presented.data);
    }
  },
  saveResourceActivations: async (api, data) => {
    const connectorId = formText(data, 'connectorId');
    let candidate: unknown;
    try { candidate = JSON.parse(formText(data, 'resourceActivations')); }
    catch { return operationFailure(422, { status: 'invalid', message: 'Resource activation changes are invalid.' }); }
    const resources = Array.isArray(candidate) ? candidate : [];
    const parsed = resourceActivationBatchRequestSchema.safeParse({ resources });
    if (!connectorId || !parsed.success) return operationFailure(422, { status: 'invalid', message: 'Resource activation changes are invalid.' });
    try {
      const activationResponse = await api.downstreamMcpConnectors.saveResourceActivations(connectorId, parsed.data);
      return { activationResponse };
    } catch (error) {
      const failure = presentActionFailure(error, 'Resource activation');
      const presented = await presentSaveFailureWithReconciliation({
        originalError: error,
        presentOriginal: () => ({ status: failure.status, data: { ...failure.data, connectorId } }),
        loadAuthoritative: () => api.downstreamMcpConnectors.resources(connectorId),
        presentAuthoritative: (catalog) => ({
          authoritativeResourceResponse: {
            connector_id: connectorId,
            resources: catalog.resources.map((resource) => ({
              resource_id: resource.uri,
              kind: resource.kind,
              activation_status: resource.activation_status
            }))
          }
        })
      });
      return operationFailure(presented.status, presented.data);
    }
  },
  delete: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const id = formText(data, 'connectorId');
    let nextConnectorId: string | undefined;
    try {
      await api.downstreamMcpConnectors.delete(id);
      nextConnectorId = (await api.downstreamMcpConnectors.list()).connectors[0]?.connector_id;
    } catch (error) { return presentActionFailure(error, 'Deletion'); }
    return operationRedirect(location(nextConnectorId));
  }
};
