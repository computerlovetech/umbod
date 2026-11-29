import { expect, test } from 'vitest';
import type { PortableConnectorRuntime, PortableConnectorTools } from './domain/schemas.js';
import type { Transport, TransportRequest } from '../infrastructure/transport.js';
import { submittedConnector, unconfiguredConnector } from './fixtures.test-support.js';
import { PortableConnectorsRoute } from './http-route.js';

test('uses the portable catalog and configuration operations with validated wire bodies', async (): Promise<void> => {
  const requests: TransportRequest<unknown>[] = [];
  const configuration = { workspace: 'Team', mode: 'preview' };
  const saved = { ...unconfiguredConnector, connector: { ...submittedConnector, configured: true }, configuration };
  const transport: Transport = {
    request: async <T>(request: TransportRequest<T>): Promise<T> => {
      requests.push(request);
      if (!request.outputSchema) throw new Error('A response schema is required.');
      if (request.path.endsWith('/configuration')) {
        if (request.method === 'GET') return request.outputSchema.parse(unconfiguredConnector);
        if (request.requestBody?.kind !== 'json') throw new Error('A validated JSON body is required.');
        const { schema, value } = request.requestBody;
        expect(schema.parse(value)).toEqual({ configuration });
        expect(schema.safeParse({ configuration, status: 'active' }).success).toBe(false);
        expect(schema.safeParse({ configuration: { workspace: 42 } }).success).toBe(false);
        return request.outputSchema.parse(saved);
      }
      expect(request.outputSchema.safeParse({ connectors: [{ ...submittedConnector, status: 'active' }] }).success).toBe(false);
      expect(request.outputSchema.safeParse({ connectors: [{ ...submittedConnector, connector_id: 'wrong' }] }).success).toBe(false);
      return request.outputSchema.parse({ connectors: [submittedConnector] });
    }
  };
  const api = new PortableConnectorsRoute(transport);
  const { signal } = new AbortController();
  const path = `/admin/connectors/portable/${submittedConnector.connector_id}/configuration`;
  await expect(api.list()).resolves.toEqual({ connectors: [submittedConnector] });
  await expect(api.getConfiguration(submittedConnector.connector_id, signal)).resolves.toEqual(unconfiguredConnector);
  await expect(api.replaceConfiguration(submittedConnector.connector_id, { configuration }, signal)).resolves.toEqual(saved);
  expect(requests.map(({ method, path, signal }) => ({ method, path, signal }))).toEqual([
    { method: 'GET', path: '/admin/connectors/portable', signal: undefined },
    { method: 'GET', path, signal },
    { method: 'PUT', path, signal }
  ]);
});

test('checks candidate configuration with the bounded shape and shared result schema', async (): Promise<void> => {
  const { signal } = new AbortController();
  const input = { configuration: { workspace: 'Unsaved', mode: 'preview' } };
  const transport: Transport = {
    request: async <T>(request: TransportRequest<T>): Promise<T> => {
      expect(request).toMatchObject({
        method: 'POST', path: '/admin/connectors/portable/connector%2Fid/configuration/validations', signal
      });
      if (request.requestBody?.kind !== 'json' || !request.outputSchema) throw new Error('Input and output schemas are required.');
      const { schema, value } = request.requestBody;
      expect(schema.parse(value)).toEqual(input);
      expect(schema.safeParse({ ...input, status: 'active' }).success).toBe(false);
      expect(schema.safeParse({ configuration: { workspace: 42 } }).success).toBe(false);
      expect(request.outputSchema.safeParse({ valid: 'yes' }).success).toBe(false);
      expect(request.outputSchema.safeParse({ valid: false, field_messages: { workspace: 42 } }).success).toBe(false);
      return request.outputSchema.parse({ valid: true, message: null, field_messages: null });
    }
  };
  await expect(new PortableConnectorsRoute(transport).checkConfiguration('connector/id', input, signal))
    .resolves.toStrictEqual({ valid: true, message: undefined, field_messages: undefined });
});

test.each<PortableConnectorTools>([
  { status: 'available', tools: [{ operation_name: 'lookup', description: 'Find a record', input_schema: { properties: { name: { type: 'string', enum: ['a', 'b'] } } } }] },
  { status: 'keys_only', tool_keys: ['lookup'] },
  { status: 'unavailable' }
])('reads and validates the $status tools inventory', async (payload): Promise<void> => {
  const { signal } = new AbortController();
  const transport: Transport = {
    request: async <T>(request: TransportRequest<T>): Promise<T> => {
      expect(request).toMatchObject({ method: 'GET', path: '/admin/connectors/portable/connector%2Fid/tools', signal });
      expect(request.requestBody).toBeUndefined();
      if (!request.outputSchema) throw new Error('A response schema is required.');
      expect(request.outputSchema.safeParse({ status: 'available', tools: [{ operation_name: 'lookup', description: '', input_schema: [] }] }).success).toBe(false);
      expect(request.outputSchema.safeParse({ status: 'keys_only' }).success).toBe(false);
      expect(request.outputSchema.safeParse({ status: 'failed' }).success).toBe(false);
      return request.outputSchema.parse(payload);
    }
  };
  await expect(new PortableConnectorsRoute(transport).getTools('connector/id', signal)).resolves.toEqual(payload);
});

test('uses shared publication and batch activation routes, then refreshes runtime state', async (): Promise<void> => {
  const requests: TransportRequest<unknown>[] = [];
  const activationBodies: unknown[] = [];
  const runtime: PortableConnectorRuntime = {
    supported: true, published: false, ready: true, diagnostic: 'ready', can_publish: true,
    tools: [{ operation_name: 'tool/name +', enabled: false, can_enable: true, invocation_mode: 'direct', policy_revision: 0 }]
  };
  const transport: Transport = {
    request: async <T>(request: TransportRequest<T>): Promise<T> => {
      requests.push(request);
      if (!request.outputSchema) throw new Error('A response schema is required.');
      if (request.path.endsWith('/publication')) {
        expect(request.requestBody).toBeUndefined();
        expect(request.outputSchema.safeParse(runtime).success).toBe(false);
        return request.outputSchema.parse({ connector_id: 'connector/id', publication_status: request.method === 'PUT' ? 'published' : 'unpublished' });
      }
      if (request.path.endsWith('/tools/activation')) {
        if (request.requestBody?.kind !== 'json') throw new Error('A validated JSON body is required.');
        const { schema, value } = request.requestBody;
        const item = { tool_id: 'tool/name +', activation_status: 'disabled' };
        const policy = { tool_id: item.tool_id, invocation_mode: 'ask', expected_policy_revision: 0 };
        activationBodies.push(schema.parse(value));
        expect(schema.safeParse({ tools: [item, policy] }).success).toBe(false);
        expect(schema.safeParse({ tools: [{ tool_id: item.tool_id, invocation_mode: 'ask' }] }).success).toBe(false);
        expect(schema.safeParse({ tools: [{ ...policy, expected_policy_revision: -1 }] }).success).toBe(false);
        expect(request.outputSchema.safeParse({ connector_id: submittedConnector.connector_id, tools: [item] }).success).toBe(false);
        const tools = [{ ...item, invocation_mode: 'ask', policy_revision: 1 }];
        expect(request.outputSchema.safeParse({ connector_id: 'portable:connector/id', tools }).success).toBe(false);
        return request.outputSchema.parse({ connector_id: submittedConnector.connector_id, tools });
      }
      expect(request.outputSchema.safeParse({ ...runtime, diagnostic: undefined }).success).toBe(false);
      expect(request.outputSchema.safeParse({ ...runtime, diagnostic: 'unknown' }).success).toBe(false);
      expect(request.outputSchema.safeParse({ ...runtime, tools: [{ ...runtime.tools[0], invocation_mode: undefined }] }).success).toBe(false);
      expect(request.outputSchema.safeParse({ ...runtime, tools: [{ ...runtime.tools[0], policy_revision: -1 }] }).success).toBe(false);
      return request.outputSchema.parse(runtime);
    }
  };
  const api = new PortableConnectorsRoute(transport);
  const { signal } = new AbortController();
  await expect(api.getRuntime('connector/id', signal)).resolves.toEqual(runtime);
  await expect(api.setPublication('connector/id', true, signal)).resolves.toEqual(runtime);
  await expect(api.setPublication('connector/id', false, signal)).resolves.toEqual(runtime);
  await expect(api.setToolActivation('connector/id', 'tool/name +', false, signal)).resolves.toEqual(runtime);
  await expect(api.setToolPolicy('connector/id', 'tool/name +', 'ask', 0, signal)).resolves.toEqual(runtime);

  expect(activationBodies).toEqual([
    { tools: [{ tool_id: 'tool/name +', activation_status: 'disabled' }] },
    { tools: [{ tool_id: 'tool/name +', invocation_mode: 'ask', expected_policy_revision: 0 }] }
  ]);
  const root = '/admin/connectors/portable/connector%2Fid';
  expect(requests.map(({ method, path, signal }) => ({ method, path, signal }))).toEqual([
    { method: 'GET', path: `${root}/runtime`, signal },
    { method: 'PUT', path: `${root}/publication`, signal },
    { method: 'GET', path: `${root}/runtime`, signal },
    { method: 'DELETE', path: `${root}/publication`, signal },
    { method: 'GET', path: `${root}/runtime`, signal },
    { method: 'PUT', path: `${root}/tools/activation`, signal },
    { method: 'GET', path: `${root}/runtime`, signal },
    { method: 'PUT', path: `${root}/tools/activation`, signal },
    { method: 'GET', path: `${root}/runtime`, signal }
  ]);
});
