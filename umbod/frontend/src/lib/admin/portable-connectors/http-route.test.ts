import { expect, test } from 'vitest';
import { approvedHttpTargetSchema, portableHttpAuthenticationSchema } from './domain/http-authentication.js';
import { portableRevisionReportSchema } from './domain/revision.js';
import type { PortableConnectorRuntime, PortableConnectorTools } from './domain/schemas.js';
import { HttpError, type Transport, type TransportRequest } from '../infrastructure/transport.js';
import { availableRevision, revisionDependencies, revisionPair, revisionReceipt, revisionReport, submittedConnector, unchangedRejectedRevisionReport, unconfiguredConnector } from './fixtures.test-support.js';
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

test('deletes the connector resource and expects an empty 204 response', async (): Promise<void> => {
  const request = async <T>(options: TransportRequest<T>): Promise<T> => {
    expect(options).toEqual({ method: 'DELETE', path: '/admin/connectors/portable/connector%2Fid', signal, expectedStatus: 204 });
    return undefined as T;
  };
  const { signal } = new AbortController();
  await expect(new PortableConnectorsRoute({ request }).delete('connector/id', signal)).resolves.toBeUndefined();
});

test('validates OAuth2 metadata separately from Basic client credentials and author requirements', (): void => {
  const metadata = { origin: 'https://tracker.example', authentication_type: 'oauth2',
    token_endpoint: 'https://issuer.example/oauth2/token', scopes: ['read', 'files:write'] };
  const target = { target_id: 'tracker', description: 'Records', authentication_requirement: 'oauth2',
    scopes: ['read'], authentication: metadata, token_headers: {} };
  const payload = { active_revision_id: revisionPair.expected_active_revision_id, targets: [target] };
  expect(portableHttpAuthenticationSchema.parse(payload)).toEqual(payload);
  for (const invalid of [
    { authentication: { ...metadata, client_id: 'private' } },
    { authentication: { ...metadata, client_secret: 'private' } },
    { scopes: ['missing'] }, { token_headers: { key: 'X-Key' } }, { authentication_requirement: 'none' }
  ]) {
    expect(portableHttpAuthenticationSchema.safeParse({ ...payload, targets: [{ ...target, ...invalid }] }).success).toBe(false);
  }
  const input = { ...metadata, client_id: 'id', client_secret: 'secret' };
  expect(approvedHttpTargetSchema.parse(input)).toEqual(input);
  for (const token_endpoint of ['http://issuer.example/token', 'https://issuer.example:443/token', 'https://issuer.example/token?',
    'https://issuer.example/token#', 'https://user@issuer.example/token', 'https://127.0.0.1/token', 'https://issuer.internal/token',
    'https://issuer.example/../token', 'https://issuer.example/%2e/token', 'https://issuer.example//token']) {
    expect(approvedHttpTargetSchema.safeParse({ ...input, token_endpoint }).success).toBe(false);
  }
  for (const invalid of [
    { scopes: ['read', 'read'] }, { scopes: ['bad scope'] }, { scopes: ['a'.repeat(129)] },
    { scopes: Array.from({ length: 33 }, (_, index) => String(index)) },
    { client_id: 'id:secret' }, { client_secret: '' }, { client_authentication: 'post' }
  ]) expect(approvedHttpTargetSchema.safeParse({ ...input, ...invalid }).success).toBe(false);
});

test('reads HTTP authentication metadata and uses revision-guarded PUT and DELETE with empty acknowledgments', async (): Promise<void> => {
  const requests: TransportRequest<unknown>[] = [];
  const updates: unknown[] = [];
  const { signal } = new AbortController();
  const id = 'connector/id';
  const root = '/admin/connectors/portable/connector%2Fid/http-authentication';
  const revision = revisionPair.expected_active_revision_id;
  const origin = 'https://tracker.example';
  const scope = { expected_active_revision_id: revision, origin };
  const target = { target_id: 'tracker', description: 'Read tracker items.', token_headers: {}, authentication: null };
  const bearer = { ...scope, authentication_type: 'bearer', bearer_token: 'abc-123=' } as const;
  const noAuthentication = { ...scope, authentication_type: 'none' } as const;
  const metadata = { origin, authentication_type: 'bearer' };
  const mapped = { ...target, target_id: 'mapped', token_headers: { default: 'X-Key' }, authentication: { origin, authentication_type: 'header_token' } };
  const header = { ...scope, authentication_type: 'header_token', header_tokens: { default: '!'.repeat(4095) + '~' } } as const;
  const payload = {
    active_revision_id: revision,
    targets: [target, { ...target, target_id: 'other', authentication: metadata }, mapped]
  };
  const transport: Transport = {
    request: async <T>(request: TransportRequest<T>): Promise<T> => {
      requests.push(request);
      if (request.method === 'GET') {
        if (!request.outputSchema) throw new Error('Expected HTTP authentication response validation');
        expect(request.outputSchema.safeParse({ ...payload, active_revision_id: 'invalid' }).success).toBe(false);
        expect(request.outputSchema.safeParse({
          ...payload, targets: [{ ...target, authentication: { ...metadata, bearer_token: 'unexpected' } }]
        }).success).toBe(false);
        expect(request.outputSchema.safeParse({
          ...payload, targets: [{ ...mapped, authentication: { ...mapped.authentication, header_tokens: { default: 'unexpected' } } }]
        }).success).toBe(false);
        const tooMany = Object.fromEntries(Array.from({ length: 17 }, (_, i) => [`key_${i}`, `X-Key-${i}`]));
        for (const token_headers of [null, undefined, {}, { Bad: 'X-Key' }, { ['a'.repeat(65)]: 'X-Key' }, tooMany]) {
          expect(request.outputSchema.safeParse({ ...payload, targets: [{ ...mapped, token_headers }] }).success).toBe(false);
        }
        return request.outputSchema.parse(payload);
      }
      expect(request.expectedStatus).toBe(204);
      if (request.method === 'PUT') {
        if (request.requestBody?.kind !== 'json') throw new Error('Expected HTTP authentication request validation');
        const { schema, value } = request.requestBody;
        updates.push(schema.parse(value));
        for (const origin of ['http://tracker.example', 'https://tracker.example:443', 'https://127.0.0.1',
          'https://tracker.example/records', 'https://tracker.example?', 'https://name@tracker.example', 'https://tracker.example#']) {
          expect(schema.safeParse({ ...noAuthentication, origin }).success).toBe(false);
        }
        for (const token of [undefined, '', 'a b', 'a\n', '\t', 'é', '\x7f', 'a'.repeat(4097)]) {
          expect(schema.safeParse({ ...header, header_tokens: { default: 'ok', other: token } }).success).toBe(false);
        }
        expect(schema.safeParse({ ...header, bearer_token: 'unexpected' }).success).toBe(false);
        expect(schema.safeParse({ ...header, token_headers: { default: 'X-Other' } }).success).toBe(false);
        const slots = Object.fromEntries(Array.from({ length: 16 }, (_, i) => [`key_${i}`, 'token']));
        expect(schema.safeParse({ ...header, header_tokens: slots }).success).toBe(true);
        for (const header_tokens of [{}, { ...slots, extra: 'token' }, { Bad: 'token' }, { ['a'.repeat(65)]: 'token' }]) {
          expect(schema.safeParse({ ...header, header_tokens }).success).toBe(false);
        }
        expect(schema.safeParse({ ...noAuthentication, bearer_token: 'unexpected' }).success).toBe(false);
        expect(schema.safeParse({ ...bearer, bearer_token: undefined }).success).toBe(false);
        expect(schema.safeParse({ ...bearer, bearer_token: 'a b' }).success).toBe(false);
        expect(schema.safeParse({ ...bearer, bearer_token: 'abc\n' }).success).toBe(false);
        expect(schema.safeParse({ ...bearer, bearer_token: 'a'.repeat(4097) }).success).toBe(false);
      } else {
        expect(request.requestBody).toBeUndefined();
      }
      return undefined as T;
    }
  };
  const api = new PortableConnectorsRoute(transport);
  await expect(api.getHttpAuthentication(id, signal)).resolves.toStrictEqual(payload);
  await expect(api.saveHttpAuthentication(id, 'tracker', { ...bearer, origin: 'https://TRACKER.example/' }, signal)).resolves.toBeUndefined();
  await expect(api.saveHttpAuthentication(id, 'tracker', noAuthentication, signal)).resolves.toBeUndefined();
  await expect(api.saveHttpAuthentication(id, 'mapped', header, signal)).resolves.toBeUndefined();
  await expect(api.removeHttpAuthentication(id, 'tracker', revision, signal)).resolves.toBeUndefined();
  await expect(api.removeHttpAuthentication(id, 'tracker', 'invalid', signal)).rejects.toMatchObject({ direction: 'outbound' });
  expect(updates).toEqual([bearer, noAuthentication, header]);
  expect(requests.map(({ method, path, signal }) => ({ method, path, signal }))).toEqual([
    { method: 'GET', path: root, signal },
    { method: 'PUT', path: `${root}/tracker`, signal },
    { method: 'PUT', path: `${root}/tracker`, signal },
    { method: 'PUT', path: `${root}/mapped`, signal },
    { method: 'DELETE', path: `${root}/tracker?expected_active_revision_id=${revision}`, signal }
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
  { status: 'unavailable' }
])('reads and validates the $status tools inventory', async (payload): Promise<void> => {
  const { signal } = new AbortController();
  const transport: Transport = {
    request: async <T>(request: TransportRequest<T>): Promise<T> => {
      expect(request).toMatchObject({ method: 'GET', path: '/admin/connectors/portable/connector%2Fid/tools', signal });
      expect(request.requestBody).toBeUndefined();
      if (!request.outputSchema) throw new Error('A response schema is required.');
      expect(request.outputSchema.safeParse({ status: 'available', tools: [{ operation_name: 'lookup', description: '', input_schema: [] }] }).success).toBe(false);
      expect(request.outputSchema.safeParse({ status: 'failed' }).success).toBe(false);
      return request.outputSchema.parse(payload);
    }
  };
  await expect(new PortableConnectorsRoute(transport).getTools('connector/id', signal)).resolves.toEqual(payload);
});

test('uses shared publication and acknowledges a combined batch tool settings request', async (): Promise<void> => {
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
        expect(schema.safeParse({ tools: [] }).success).toBe(false);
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
  const changes = { tools: [{ tool_id: 'tool/name +', activation_status: 'disabled', invocation_mode: 'ask', expected_policy_revision: 0 }] } as const;
  await expect(api.saveToolSettings('connector/id', { tools: [...changes.tools] }, signal)).resolves.toEqual({
    connector_id: submittedConnector.connector_id,
    tools: [{ tool_id: 'tool/name +', activation_status: 'disabled', invocation_mode: 'ask', policy_revision: 1 }]
  });

  expect(activationBodies).toEqual([changes]);
  const root = '/admin/connectors/portable/connector%2Fid';
  expect(requests.map(({ method, path, signal }) => ({ method, path, signal }))).toEqual([
    { method: 'GET', path: `${root}/runtime`, signal },
    { method: 'PUT', path: `${root}/publication`, signal },
    { method: 'GET', path: `${root}/runtime`, signal },
    { method: 'DELETE', path: `${root}/publication`, signal },
    { method: 'GET', path: `${root}/runtime`, signal },
    { method: 'PUT', path: `${root}/tools/activation`, signal }
  ]);
});

test('reads exact Portable revision metadata and submits the same strict pair and signal to inspect and apply', async (): Promise<void> => {
  const root = '/admin/connectors/portable/connector%2Fid/revision';
  const { signal } = new AbortController();
  const requests: TransportRequest<unknown>[] = [];
  const active = { active_revision_id: availableRevision.active_revision_id };
  const responses = new Map([
    [root, active], [`${root}/status`, availableRevision], [`${root}/inspect`, revisionReport], [`${root}/apply`, revisionReceipt]
  ]);

  const route = new PortableConnectorsRoute({
    request: async <T>(request: TransportRequest<T>): Promise<T> => {
      requests.push(request);
      if (!request.outputSchema) throw new Error('Expected validated response');
      if (request.method === 'POST') {
        if (request.requestBody?.kind !== 'json') throw new Error('Expected an exact revision pair');
        const { schema, value } = request.requestBody;
        expect(schema.parse(value)).toEqual(revisionPair);
        expect(schema.safeParse({ ...revisionPair, draft_id: submittedConnector.connector_id }).success).toBe(false);
        expect(schema.safeParse({ ...revisionPair, candidate_revision_id: 'not-a-uuid' }).success).toBe(false);
      } else {
        expect(request.requestBody).toBeUndefined();
      }
      return request.outputSchema.parse(responses.get(request.path));
    }
  });

  await expect(route.getActiveRevision('connector/id', signal)).resolves.toEqual(active);
  await expect(route.getRevisionStatus('connector/id', signal)).resolves.toEqual(availableRevision);
  await expect(route.inspectRevision('connector/id', revisionPair, signal)).resolves.toEqual(revisionReport);
  await expect(route.applyRevision('connector/id', revisionPair, signal)).resolves.toEqual(revisionReceipt);
  expect(requests.map(({ method, path, signal }) => ({ method, path, signal }))).toEqual([
    { method: 'GET', path: root, signal },
    { method: 'GET', path: `${root}/status`, signal },
    { method: 'POST', path: `${root}/inspect`, signal },
    { method: 'POST', path: `${root}/apply`, signal }
  ]);
});

test('credential writes block redirects and expose only approved conflict codes', async (): Promise<void> => {
  const token = 'never-echo-token';
  const transport: Transport = {
    request: <T>(request: TransportRequest<T>): Promise<T> => {
      expect(request.redirect).toBe('error');
      return Promise.reject(new HttpError(409, token, { detail: { code: 'portable_revision_apply_state_changed', input: token }, token }));
    }
  };
  const api = new PortableConnectorsRoute(transport);
  const { signal } = new AbortController();
  const id = submittedConnector.connector_id;
  const binding = { origin: 'https://tracker.example', authentication_type: 'bearer' as const, bearer_token: token };
  const expected = { status: 409, statusText: '', body: { detail: { code: 'portable_revision_apply_state_changed' } } };
  await expect(api.applyRevision(id, {
    ...revisionPair, review_id: revisionDependencies.review_id, http_authentication: { tracker: binding }
  }, signal)).rejects.toMatchObject(expected);
  await expect(api.saveHttpAuthentication(id, 'tracker', {
    ...binding, expected_active_revision_id: revisionPair.expected_active_revision_id
  }, signal)).rejects.toMatchObject(expected);
});

test('validates dependency evidence and sends only the reviewed pair, digest and complete credentials without redirects', async (): Promise<void> => {
  const { signal } = new AbortController();
  const report = { ...revisionReport, dependencies: revisionDependencies };
  const input = {
    ...revisionPair, review_id: revisionDependencies.review_id,
    http_authentication: {
      project: { origin: 'https://project.example', authentication_type: 'header_token', header_tokens: { key: 'secret', client: 'id' } },
      tracker: { origin: 'https://tracker.example', authentication_type: 'none' }
    }
  } as const;
  const route = new PortableConnectorsRoute({
    request: <T>(request: TransportRequest<T>): Promise<T> => {
      if (!request.outputSchema || request.requestBody?.kind !== 'json') throw new Error('Expected validated JSON');
      const { schema, value } = request.requestBody;
      if (request.path.endsWith('/inspect')) {
        expect(schema.safeParse(input).success).toBe(false);
        return Promise.resolve(request.outputSchema.parse(report));
      }
      expect(request.redirect).toBe('error');
      expect(schema.parse(value)).toEqual(input);
      expect(schema.safeParse({ ...revisionPair, review_id: input.review_id }).success).toBe(false);
      expect(schema.safeParse({ ...revisionPair, http_authentication: {} }).success).toBe(false);
      expect(schema.safeParse({ ...input, http_authentication: {
        tracker: { ...input.http_authentication.tracker, bearer_token: 'unexpected' }
      } }).success).toBe(false);
      return Promise.resolve(request.outputSchema.parse(revisionReceipt));
    }
  });
  const id = submittedConnector.connector_id;
  await expect(route.inspectRevision(id, revisionPair, signal)).resolves.toEqual(report);
  await expect(route.applyRevision(id, input, signal)).resolves.toEqual(revisionReceipt);
});

test('accepts null offline dependencies but refuses incomplete reviews, duplicate targets and disclosed tokens', (): void => {
  expect(portableRevisionReportSchema.parse({ ...revisionReport, dependencies: null }).dependencies).toBeUndefined();
  const target = revisionDependencies.targets[0];
  for (const invalid of [
    { review_id: 'F'.repeat(64) }, { review_id: 'a'.repeat(63) }, { raw_http: undefined },
    { targets: [target, target] }, { targets: [{ ...target, bearer_token: 'secret' }] },
    { targets: [{ ...target, action: 'retain', authentication_type: null, origin: null }] }
  ]) {
    expect(portableRevisionReportSchema.safeParse({ ...revisionReport, dependencies: { ...revisionDependencies, ...invalid } }).success).toBe(false);
  }
});

test('decodes an unchanged schema that rejects the saved configuration as a blocked revision report', (): void => {
  const report = portableRevisionReportSchema.parse(unchangedRejectedRevisionReport);
  expect(report.configuration).toEqual({ schema_changed: false, saved_configuration: 'rejected' });
  expect(report.blockers).toEqual([{ code: 'saved_configuration_rejected', operation_name: undefined }]);
  expect(portableRevisionReportSchema.safeParse({
    ...unchangedRejectedRevisionReport,
    blockers: [{ code: 'ask_policy', operation_name: 'lookup' }]
  }).success).toBe(false);
});

test('decodes an unblocked revision report that adds a tool', (): void => {
  const report: typeof revisionReport = {
    ...revisionReport,
    tools: { added: ['new_tool'], removed: [], changed: [] }
  };
  expect(portableRevisionReportSchema.parse(report)).toEqual(report);
});

test('rejects malformed or undisclosed revision evidence instead of treating it as success', async (): Promise<void> => {
  let payload: unknown;
  const route = new PortableConnectorsRoute({
    request: async <T>(request: TransportRequest<T>): Promise<T> => {
      if (!request.outputSchema) throw new Error('Expected validated response');
      return request.outputSchema.parse(payload);
    }
  });
  const { signal } = new AbortController();
  const id = submittedConnector.connector_id;
  payload = { ...availableRevision, published: false };
  await expect(route.getRevisionStatus(id, signal)).rejects.toThrow();
  payload = { ...availableRevision, candidate_revision_id: null };
  await expect(route.getRevisionStatus(id, signal)).resolves.toEqual(payload);
  payload = { ...revisionReport, source: 'not part of the projection' };
  await expect(route.inspectRevision(id, revisionPair, signal)).rejects.toThrow();
  payload = { ...revisionReport, tools: { ...revisionReport.tools, removed: ['removed_tool'] } };
  await expect(route.inspectRevision(id, revisionPair, signal)).rejects.toThrow();
  payload = { ...revisionReport, tools: { ...revisionReport.tools, changed: [{
    operation_name: 'lookup_record', fields: [{ field: 'input_schema', before: null, after: { type: 'object' } }]
  }] } };
  await expect(route.inspectRevision(id, revisionPair, signal)).rejects.toThrow();
  payload = { ...revisionReport, tools: { ...revisionReport.tools, changed: [{
    operation_name: 'lookup_record', fields: [{ field: 'output_schema', before: { items: [{ ['__proto__']: undefined }] }, after: null }]
  }] } };
  await expect(route.inspectRevision(id, revisionPair, signal)).rejects.toThrow();
  payload = { ...revisionReport, blockers: [{ code: 'ask_policy', operation_name: 'lookup_record' }, { code: 'operation_set_changed', operation_name: null }] };
  await expect(route.inspectRevision(id, revisionPair, signal)).resolves.toMatchObject({ blockers: [
    { code: 'ask_policy', operation_name: 'lookup_record' }, { code: 'operation_set_changed', operation_name: undefined }
  ] });
  payload = { ...revisionReceipt, previous_active_revision_id: undefined };
  await expect(route.applyRevision(id, revisionPair, signal)).rejects.toThrow();
});
