import { describe, expect, test } from 'vitest';
import { AdminApi } from '../infrastructure/admin-api';
import { AuthenticationRequiredError, HttpError, type Transport, type TransportRequest } from '../infrastructure/transport';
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

  test('preserves exact group identifiers on registration and rejects blank identifiers before transport', async () => {
    const transport = new InMemoryOperationTransport([]);
    const api = new AdminApi(transport);
    expect(await groupPermissionsOperations.registerPermissionGroup(api, form({ groupId: ' ' }))).toMatchObject({ status: 'rejected', groupId: '' });
    expect(transport.requests).toHaveLength(0);
    expect(await groupPermissionsOperations.registerPermissionGroup(api, form({ groupId: 'Engineering' }))).toMatchObject({ status: 'registered', groupId: 'Engineering' });
    expect(transport.requests[0]).toMatchObject({ method: 'POST', path: '/admin/groups', body: { group_id: 'Engineering' } });
  });
  const shared = { ...serverFixture('billing'), authorization_mode: 'shared' as const };
  test('saves activation and policy together and keeps declaration content out of feedback', async (): Promise<void> => {
    const transport = new InMemoryOperationTransport([shared, {
      connector_kind: 'downstream_mcp', connector_id: 'billing', tools_status: 'available', discovered_at: null,
      tools: [{
        name: 'invoice', title: 'Invoice', description: 'Private declaration', input_schema: {}, output_schema: null,
        activation_status: 'enabled', invocation_mode: 'ask', policy_revision: 3
      }]
    }]);
    const result = await downstreamMcpConnectorsOperations.saveToolActivations(new AdminApi(transport), form({
      connectorId: 'billing', toolActivations: '[{"operationName":"invoice","activationStatus":"enabled"}]',
      invocationPolicies: '[{"tool_id":"invoice","mode":"ask","expected_revision":2}]'
    }));
    expect(transport.requests).toMatchObject([{ method: 'GET' }, {
      method: 'PATCH', path: '/admin/connectors/downstream_mcp/billing/capabilities?include=tools',
      body: { operations: [
        { operation: 'set_capability_activation', capability_kind: 'tool', capability_key: 'invoice', activation_status: 'enabled' },
        { operation: 'set_capability_invocation_policy', capability_kind: 'tool', capability_key: 'invoice', mode: 'ask', expected_revision: 2 }
      ] }
    }]);
    expect(result).toMatchObject({ status: 'saved', snapshot: { activations: { invoice: 'enabled' }, policies: [{ tool_id: 'invoice', mode: 'ask', revision: 3 }] } });
    expect(JSON.stringify(result)).not.toContain('Private declaration');
  });
  test('reconciles a failed downstream tool save from authoritative backend activation state', async () => {
    const transport = new InMemoryOperationTransport([shared, new HttpError(503, 'Unavailable', null), { connector_kind: 'downstream_mcp', connector_id: 'billing', tools_status: 'available', discovered_at: null, tools: [{ name: 'invoice', title: 'Invoice', description: '', input_schema: {}, output_schema: null, activation_status: 'disabled', invocation_mode: 'ask', policy_revision: 2 }] }]);
    const result = await downstreamMcpConnectorsOperations.saveToolActivations(new AdminApi(transport), form({ connectorId: 'billing', toolActivations: '[{"operationName":"invoice","activationStatus":"enabled"}]', invocationPolicies: '[]' }));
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
    const transport = new InMemoryOperationTransport([shared, { connector_kind: 'downstream_mcp', connector_id: 'billing', ...response }]);
    const data = form({ connectorId: 'billing', [field]: JSON.stringify(entries) });
    const result = await downstreamMcpConnectorsOperations[operation](new AdminApi(transport), data);
    expect(result).toMatchObject({ status: 'saved', connectorId: 'billing' });
    expect(transport.requests.map(({ method }) => method)).toEqual(['GET', 'PATCH']);
    expect(transport.requests[1].body).toEqual(body);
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
      const result = await downstreamMcpConnectorsOperations[operation](api, data);
      expect(result).toBeInstanceOf(OperationFailure);
      expect(result).toMatchObject({ status: 422, data: { status: 'invalid' } });
    }
    expect(transport.requests).toHaveLength(0);
  });
  test('rejects a file-valued connector identifier without making a request', async (): Promise<void> => {
    const transport = new InMemoryOperationTransport([]);
    const data = new FormData();
    data.set('connectorId', new File(['billing'], 'id.txt'));
    expect(await downstreamMcpConnectorsOperations.publish(new AdminApi(transport), data)).toMatchObject({ status: 422, data: { status: 'invalid' } });
    expect(transport.requests).toHaveLength(0);
  });
  test.each([['publish', 'published'], ['unpublish', 'unpublished']] as const)('returns to the selected downstream connector after %s', async (action, status): Promise<void> => {
    const transport = new InMemoryOperationTransport([{ connector_id: 'billing', publication_status: status }]);
    expect(await downstreamMcpConnectorsOperations[action](new AdminApi(transport), form({ connectorId: 'billing' }))).toEqual({
      location: '/admin/downstream-mcp-connectors?connector=billing'
    });
    expect(transport.requests).toMatchObject([{ method: 'POST', path: `/admin/connectors/downstream_mcp/billing/${action}` }]);
  });
  test('reports publication failure without exposing private detail', async (): Promise<void> => {
    const transport = new InMemoryOperationTransport([new HttpError(409, 'Conflict', { message: 'private' })]);
    expect(await downstreamMcpConnectorsOperations.publish(new AdminApi(transport), form({ connectorId: 'billing' }))).toEqual({
      status: 409, data: { status: 'failed', message: 'Publication failed. Try again.' }
    });
  });
  test('does not turn expired mutations into retryable operational failures', async () => {
    const transport = new InMemoryOperationTransport([new AuthenticationRequiredError()]);
    await expect(downstreamMcpConnectorsOperations.publish(new AdminApi(transport), form({ connectorId: 'billing' }))).rejects.toBeInstanceOf(AuthenticationRequiredError);
  });
});
