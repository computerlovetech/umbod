import { describe, expect, test } from 'vitest';
import { AdminApi } from '../infrastructure/admin-api';
import { AuthenticationRequiredError, HttpError, type Transport, type TransportRequest } from '../infrastructure/transport';
import { connectorsOperations } from './connectors';
import { serverFixture } from '../personal-mcp-servers/fixtures.test-support';
import { downstreamMcpConnectorsOperations, selectConnectionEdits } from './downstream-mcp-connectors';
import { groupPermissionsOperations } from './group-permissions';
import { OperationFailure } from './contracts';

class InMemoryOperationTransport implements Transport {
  readonly requests: TransportRequest<unknown>[] = [];
  constructor(private readonly responses: unknown[]) {}
  async request<T>(request: TransportRequest<T>): Promise<T> {
    this.requests.push(request);
    request.inputSchema?.parse(request.body);
    const response = this.responses.shift();
    if (response instanceof Error) throw response;
    return request.outputSchema ? request.outputSchema.parse(response) : undefined as T;
  }
}

function form(values: Record<string, string>): FormData {
  const data = new FormData();
  for (const [name, value] of Object.entries(values)) data.set(name, value);
  return data;
}


describe('typed browser administration operations', () => {
  test.each(['authMode', 'bearerToken'])('rejects a file-valued downstream %s before saving configuration', async (field): Promise<void> => {
    const transport = new InMemoryOperationTransport([]);
    const data = form({ edits: 'configuration', connectorId: 'billing', displayName: 'Billing', toolNamePrefix: 'billing', capabilityDescription: 'Manage billing', endpointUrl: 'https://api.example.test/mcp', publicPath: '/mcp/proxies/billing', authMode: 'static_bearer', bearerToken: 'replacement-token' });
    data.set(field, new File(['not a form value'], 'auth.txt'));
    expect(await downstreamMcpConnectorsOperations.configure(new AdminApi(transport), data)).toMatchObject({ status: 422, data: { status: 'invalid' } });
    expect(transport.requests).toHaveLength(0);
  });
  test.each([
    ['displayName', 'New display name', 'PATCH'],
    ['endpointUrl', 'https://other.example/mcp', 'PUT'],
    ['bearerToken', 'replacement', 'PUT']
  ])('submits only the edited downstream section for %s', async (name, value, method): Promise<void> => {
    const connector = { ...serverFixture('billing'), authorization_mode: 'shared' as const, auth_mode: 'static_bearer' as const, credential_configured: true };
    const data = form({
      connectorId: connector.connector_id, displayName: connector.display_name, toolNamePrefix: connector.tool_name_prefix,
      capabilityDescription: connector.capability_description, endpointUrl: connector.endpoint_url, publicPath: connector.public_path,
      authMode: connector.auth_mode, headerType: connector.header_type, [name]: value
    });
    selectConnectionEdits(data, connector);
    const transport = new InMemoryOperationTransport([connector, method === 'PATCH' ? connector : new HttpError(422, 'Invalid', { detail: { code: 'fresh_credentials_required' } })]);
    const result = await downstreamMcpConnectorsOperations.configure(new AdminApi(transport), data);
    expect(transport.requests.map((request) => request.method)).toEqual(['GET', method]);
    if (method === 'PATCH') {
      expect(transport.requests[1].body).toEqual({ display_name: value });
    } else {
      expect(transport.requests[1].requestBody).toMatchObject({ kind: 'json', value: { configuration: { auth_mode: connector.auth_mode } } });
      expect(transport.requests[1].requestBody).not.toHaveProperty('value.metadata');
      expect(result).toHaveProperty('data.message', expect.stringContaining('Re-enter credentials'));
    }
  });

  test.each([
    [422, { detail: { code: 'fresh_credentials_required' } }, 'Re-enter credentials'],
    [503, {}, 'Reload']
  ] as const)('combined save failure (%i) gives recovery guidance without claiming partial success', async (status, body, guidance): Promise<void> => {
    const connector = { ...serverFixture('billing'), authorization_mode: 'shared' as const, auth_mode: 'none' as const };
    const data = form({
      connectorId: connector.connector_id, displayName: 'Accounting', toolNamePrefix: connector.tool_name_prefix,
      capabilityDescription: connector.capability_description, endpointUrl: 'https://other.example/mcp', publicPath: connector.public_path,
      authMode: connector.auth_mode
    });
    selectConnectionEdits(data, connector);
    const transport = new InMemoryOperationTransport([connector, new HttpError(status, 'private', body)]);
    const result = await downstreamMcpConnectorsOperations.configure(new AdminApi(transport), data);
    expect(transport.requests.map((request) => request.method)).toEqual(['GET', 'PUT']);
    expect(transport.requests[1].requestBody).toMatchObject({
      kind: 'json', value: { configuration: { endpoint_url: 'https://other.example/mcp', auth_mode: 'none' } }
    });
    expect(transport.requests[1].requestBody).toHaveProperty('value.metadata', { display_name: 'Accounting' });
    expect(result).toHaveProperty('data.message', expect.stringContaining(guidance));
    expect(JSON.stringify(result)).not.toMatch(/was saved|private/i);
  });

  test('metadata-only edits do not require connection fields', async (): Promise<void> => {
    const connector = { ...serverFixture('billing'), authorization_mode: 'shared' as const };
    const transport = new InMemoryOperationTransport([connector, connector]);
    const data = form({ connectorId: 'billing', edits: 'metadata', toolNamePrefix: 'finance' });
    await downstreamMcpConnectorsOperations.configure(new AdminApi(transport), data);
    expect(transport.requests.map((request) => request.method)).toEqual(['GET', 'PATCH']);
    expect(transport.requests[1].body).toEqual({ tool_name_prefix: 'finance' });
  });

  test('missing authentication mode cannot implicitly remove an existing credential', async (): Promise<void> => {
    const transport = new InMemoryOperationTransport([]);
    const data = form({
      edits: 'configuration', connectorId: 'billing', displayName: 'Billing', toolNamePrefix: 'billing', capabilityDescription: 'Manage billing',
      endpointUrl: 'https://api.example.test/mcp', publicPath: '/mcp/proxies/billing'
    });
    expect(await downstreamMcpConnectorsOperations.configure(new AdminApi(transport), data)).toMatchObject({ status: 422 });
    expect(transport.requests).toHaveLength(0);
  });

  test('checks the loaded revision and omits blank configured credentials', async (): Promise<void> => {
    const transport = new InMemoryOperationTransport([{ valid: true }]);
    const revision = 'a'.repeat(64);
    const data = form({ connectorId: 'billing', host: 'api.example.test', token: '', __secret_fields: 'token', __revision: revision });
    expect(await connectorsOperations.checkConfiguration(new AdminApi(transport), data)).toMatchObject({ status: 'check-valid' });
    expect(transport.requests[0].requestBody).toMatchObject({
      kind: 'json', value: { expected_revision: revision, configuration: { host: 'api.example.test' } }
    });
    if (transport.requests[0].requestBody?.kind !== 'json') throw new Error('Expected JSON settings');
    const { schema, value } = transport.requests[0].requestBody;
    expect(schema.parse(value)).toEqual({ expected_revision: revision, configuration: { host: 'api.example.test' } });
  });

  test.each([
    [422, 'fresh_credentials_required', 'Re-enter credentials'],
    [422, 'configuration_invalid', 'Check the settings'],
    [503, 'configuration_unavailable', 'Try again later'],
    [503, 'configuration_write_unconfirmed', 'Reload the configuration'],
    [409, 'configuration_changed', 'Reload before editing']
  ] as const)('reports safe native recovery for %s %s after one save', async (status, code, message): Promise<void> => {
    const transport = new InMemoryOperationTransport([new HttpError(status, 'secret', { detail: { code }, message: 'secret' })]);
    const result = await connectorsOperations.saveConfiguration(new AdminApi(transport), form({ connectorId: 'billing', host: 'new' }));
    expect(transport.requests.map(({ method }) => method)).toEqual(['PUT']);
    expect(result).toMatchObject({ status: 'failed' });
    expect(result).toHaveProperty('errorMessage', expect.stringContaining(message));
    expect(JSON.stringify(result)).not.toContain('secret');
  });

  test('preserves safe configuration values without echoing secrets after failure', async () => {
    const transport = new InMemoryOperationTransport([new HttpError(422, 'Invalid', { detail: 'Rejected' })]);
    const data = form({ connectorId: 'billing', host: 'api.example.test', token: 'private-token', __secret_fields: 'token' });
    const result = await connectorsOperations.saveConfiguration(new AdminApi(transport), data);
    expect(result).toMatchObject({ status: 'failed', values: { host: 'api.example.test' } });
    expect(JSON.stringify(result)).not.toContain('private-token');
  });
  test('preserves exact group identifiers on registration and rejects blank identifiers before transport', async () => {
    const transport = new InMemoryOperationTransport([]);
    const api = new AdminApi(transport);
    expect(await groupPermissionsOperations.registerPermissionGroup(api, form({ groupId: ' ' }))).toMatchObject({ status: 'rejected', groupId: '' });
    expect(transport.requests).toHaveLength(0);
    expect(await groupPermissionsOperations.registerPermissionGroup(api, form({ groupId: 'Engineering' }))).toMatchObject({ status: 'registered', groupId: 'Engineering' });
    expect(transport.requests[0]).toMatchObject({ method: 'POST', path: '/admin/groups', body: { group_id: 'Engineering' } });
  });
  test('saves activation and policy together and keeps declaration content out of feedback', async (): Promise<void> => {
    const transport = new InMemoryOperationTransport([{
      connector_kind: 'native', connector_id: 'billing', tools_status: 'available', discovered_at: null,
      tools: [{
        name: 'invoice', title: 'Invoice', description: 'Private declaration', input_schema: {}, output_schema: null,
        activation_status: 'enabled', invocation_mode: 'ask', policy_revision: 3
      }]
    }]);
    const result = await connectorsOperations.saveToolActivations(new AdminApi(transport), form({
      connectorId: 'billing', toolActivations: '[{"operationName":"invoice","activationStatus":"enabled"}]',
      invocationPolicies: '[{"tool_id":"invoice","mode":"ask","expected_revision":2}]'
    }));
    expect(transport.requests).toMatchObject([{
      method: 'PATCH', path: '/admin/connectors/native/billing/capabilities?include=tools',
      body: { operations: [
        { operation: 'set_capability_activation', capability_kind: 'tool', capability_key: 'invoice', activation_status: 'enabled' },
        { operation: 'set_capability_invocation_policy', capability_kind: 'tool', capability_key: 'invoice', mode: 'ask', expected_revision: 2 }
      ] }
    }]);
    expect(result).toMatchObject({ status: 'saved', snapshot: { activations: { invoice: 'enabled' }, policies: [{ tool_id: 'invoice', mode: 'ask', revision: 3 }] } });
    expect(JSON.stringify(result)).not.toContain('Private declaration');
  });
  test('reconciles a failed native tool save from authoritative backend activation state', async () => {
    const transport = new InMemoryOperationTransport([new HttpError(503, 'Unavailable', null), { connector_kind: 'native', connector_id: 'billing', tools_status: 'available', discovered_at: null, tools: [{ name: 'invoice', title: 'Invoice', description: '', input_schema: {}, output_schema: null, activation_status: 'disabled', invocation_mode: 'ask', policy_revision: 2 }] }]);
    const result = await connectorsOperations.saveToolActivations(new AdminApi(transport), form({ connectorId: 'billing', toolActivations: '[{"operationName":"invoice","activationStatus":"enabled"}]', invocationPolicies: '[]' }));
    expect(result).toBeInstanceOf(OperationFailure);
    expect(result).toMatchObject({ status: 503, data: { snapshot: { activations: { invoice: 'disabled' }, policies: [{ tool_id: 'invoice', mode: 'ask', revision: 2 }] } } });
  });
  test.each([
    {
      operation: 'savePromptActivations',
      field: 'promptActivations',
      entries: [{ promptId: 'draft summary', activationStatus: 'enabled' }],
      body: { operations: [{ operation: 'set_capability_activation', capability_kind: 'prompt', capability_key: 'draft summary', activation_status: 'enabled' }] },
      response: { prompts: [{ name: 'draft summary', arguments: [], description: '', activation_status: 'enabled' }] }
    },
    {
      operation: 'saveResourceActivations',
      field: 'resourceActivations',
      entries: [{ resourceId: 'urn:reports:summary', activationStatus: 'disabled', kind: 'resource' }],
      body: { operations: [{ operation: 'set_capability_activation', capability_kind: 'resource', capability_key: 'urn:reports:summary', activation_status: 'disabled' }] },
      response: { resources: [{ name: 'Summary', uri: 'urn:reports:summary', description: '', activation_status: 'disabled', kind: 'resource' }] }
    }
  ] as const)('preserves string identifiers in $operation', async ({ operation, field, entries, body, response }): Promise<void> => {
    const transport = new InMemoryOperationTransport([{ connector_kind: 'native', connector_id: 'billing', ...response }]);
    const data = form({ connectorId: 'billing', [field]: JSON.stringify(entries) });
    const result = await connectorsOperations[operation](new AdminApi(transport), data);
    expect(result).toMatchObject({ status: 'saved', connectorId: 'billing' });
    expect(transport.requests).toHaveLength(1);
    expect(transport.requests[0].body).toEqual(body);
  });
  test.each([
    ['saveToolActivations', 'toolActivations', 'operationName'],
    ['savePromptActivations', 'promptActivations', 'promptId'],
    ['saveResourceActivations', 'resourceActivations', 'resourceId']
  ] as const)('rejects malformed entries in %s without making a request', async (operation, field, id): Promise<void> => {
    const transport = new InMemoryOperationTransport([]);
    const api = new AdminApi(transport);
    for (const entries of [[null, 1, {}], [{ [id]: {}, activationStatus: 'enabled', kind: 'resource' }]]) {
      const data = form({ connectorId: 'billing', [field]: JSON.stringify(entries), invocationPolicies: '[]' });
      const result = await connectorsOperations[operation](api, data);
      expect(result).toBeInstanceOf(OperationFailure);
      expect(result).toMatchObject({ status: 422, data: { status: 'invalid' } });
    }
    expect(transport.requests).toHaveLength(0);
  });
  test.each([connectorsOperations.publish, downstreamMcpConnectorsOperations.publish])('rejects a file-valued connector identifier without making a request', async (publish): Promise<void> => {
    const transport = new InMemoryOperationTransport([]);
    const data = new FormData();
    data.set('connectorId', new File(['billing'], 'id.txt'));
    expect(await publish(new AdminApi(transport), data)).toMatchObject({ status: 422, data: { status: 'invalid' } });
    expect(transport.requests).toHaveLength(0);
  });
  test.each([['publish', 'published'], ['unpublish', 'unpublished']] as const)('reports native %s from the publication receipt', async (action, status): Promise<void> => {
    const transport = new InMemoryOperationTransport([{ connector_id: 'billing', publication_status: status }]);
    expect(await connectorsOperations[action](new AdminApi(transport), form({ connectorId: 'billing' }))).toEqual({
      status, successMessage: `billing was ${status} successfully`
    });
    expect(transport.requests).toMatchObject([{ method: 'POST', path: `/admin/connectors/native/billing/${action}` }]);
  });
  test('surfaces the API message on publication failure', async (): Promise<void> => {
    const transport = new InMemoryOperationTransport([new HttpError(409, 'Conflict', { message: 'already published' })]);
    expect(await connectorsOperations.publish(new AdminApi(transport), form({ connectorId: 'billing' }))).toEqual({
      status: 'failed', errorMessage: 'already published'
    });
  });
  test('does not turn expired mutations into retryable operational failures', async () => {
    const transport = new InMemoryOperationTransport([new AuthenticationRequiredError()]);
    await expect(connectorsOperations.publish(new AdminApi(transport), form({ connectorId: 'billing' }))).rejects.toBeInstanceOf(AuthenticationRequiredError);
  });
});
