import { expect, test } from 'vitest';
import { approvedHttpTargetSchema, sdkHttpAuthenticationSchema } from './domain/http-authentication.js';
import { sdkRevisionReportSchema } from './domain/revision.js';
import type { SdkConnectorRuntime, SdkConfigurationChanges } from './domain/schemas.js';
import { HttpError, HttpTransport, type Transport, type TransportRequest } from '../infrastructure/transport.js';
import { availableRevision, pendingInstallation, revisionDependencies, revisionPair, revisionReceipt, revisionReport, submittedConnector, unchangedRejectedRevisionReport, unconfiguredConnector } from './fixtures.test-support.js';
import { AdminApi } from '../infrastructure/admin-api.js';

function sdkApi(transport: Transport): AdminApi['sdkConnectors'] {
  return new AdminApi(transport).sdkConnectors;
}

test('binds private removal reviews to the final command and interaction without a generic decision or PUT', async (): Promise<void> => {
  const connector_id = submittedConnector.connector_id;
  const active_revision_id = revisionPair.expected_active_revision_id;
  const changes = {
    configuration: {}, expected_revision: unconfiguredConnector.revision, expected_active_revision_id: active_revision_id,
    expected_http_versions: { old: crypto.randomUUID() }, http_targets: { old: null }
  };
  const interaction_id = crypto.randomUUID();
  const target = { connector_id, active_revision_id, removed: ['old'], updated: [], settings: 'replace' };
  const pending = {
    interaction_id, operation: 'save_sdk_bindings', mechanism: 'browser_review', target, receipt: null,
    consequences: ['Permanent removal'], expires_at: '2099-01-01T00:00:00Z', status: 'pending', mutation: 'not_started', next_action: 'await_decision'
  };
  let reply = Response.json(pending);
  const requests: { url: string; method: string | undefined; body: RequestInit['body'] }[] = [];
  const api = sdkApi(new HttpTransport({
    fetch: (url, init) => {
      expect(init).toMatchObject({ mode: 'same-origin', credentials: 'same-origin', cache: 'no-store', redirect: 'error' });
      requests.push({ url: url instanceof Request ? url.url : url.toString(), method: init?.method, body: init?.body });
      return Promise.resolve(reply);
    }
  })).bindingReviews;
  const { signal } = new AbortController();
  await expect(api.prepare(connector_id, { ...changes, expected_http_versions: {} }, signal)).rejects.toMatchObject({ direction: 'outbound' });
  await expect(api.prepare(connector_id, { ...changes, configuration: undefined, expected_http_versions: {}, http_targets: {} }, signal)).rejects.toMatchObject({ direction: 'outbound' });
  const review = await api.prepare(connector_id, changes, signal);
  reply = Response.json({ ...pending, interaction_id: crypto.randomUUID() });
  await expect(api.decide(review, changes, signal)).rejects.toMatchObject({ direction: 'inbound' });
  reply = Response.json(pending, { status: 201 });
  await expect(api.inspect(interaction_id, signal)).rejects.toThrow();
  reply = Response.json({ ...pending, status: 'cancelled', next_action: 'new_request' });
  await expect(api.decide(review, 'cancel', signal)).resolves.toMatchObject({ status: 'cancelled' });
  const root = '/api/admin/action-reviews';
  const url = `${root}/${interaction_id}/sdk-bindings`;
  expect(requests.map(({ body, ...request }) => ({ ...request, body: typeof body === 'string' ? JSON.parse(body) as unknown : undefined }))).toEqual([
    { url: `${root}/sdk-bindings`, method: 'POST', body: { operation: 'save_sdk_bindings', connector_id, changes } },
    { url, method: 'POST', body: { decision: 'approve', connector_id, changes } },
    { url, method: 'GET', body: undefined },
    { url, method: 'POST', body: { decision: 'cancel' } }
  ]);
});

test('tests only the saved revision over a private POST and rejects unexpected connection details', async (): Promise<void> => {
  const { connector_id } = submittedConnector;
  const { revision } = unconfiguredConnector;
  const { signal } = new AbortController();
  const requests: RequestInit[] = [];
  const api = sdkApi(new HttpTransport({
    fetch: (url, init) => {
      expect(url).toBe(`/api/admin/connectors/sdk/${connector_id}/connection-test`);
      if (!init) throw new Error('Missing probe request');
      requests.push(init);
      return Promise.resolve(Response.json(requests.length === 1 ? { status: 'failed' } : { status: 'success', body: 'private' }));
    }
  })).configuration;
  await expect(api.testConnection('not-a-uuid', revision, signal)).rejects.toMatchObject({ direction: 'outbound' });
  await expect(api.testConnection(connector_id, '', signal)).rejects.toMatchObject({ direction: 'outbound' });
  await expect(api.testConnection(connector_id, revision, signal)).resolves.toEqual({ status: 'failed' });
  expect(requests).toHaveLength(1);
  expect(requests[0]).toMatchObject({
    method: 'POST', mode: 'same-origin', cache: 'no-store', credentials: 'same-origin', redirect: 'error',
    signal, body: JSON.stringify({ expected_revision: revision })
  });
  await expect(api.testConnection(connector_id, revision, signal)).rejects.toMatchObject({ direction: 'inbound' });
  expect(requests).toHaveLength(2);
});

test('uses the SDK configuration operations with validated wire bodies', async (): Promise<void> => {
  const requests: TransportRequest<unknown>[] = [];
  const configuration = { workspace: 'Team', mode: 'preview', enabled: false, count: 0, fraction: 0.125 };
  const revision = unconfiguredConnector.revision;
  const changes = {
    expected_http_versions: { tracker: '11adcec8-dd3d-4c8f-b22b-1e4f8e22e666' },
    configuration, expected_revision: revision, expected_active_revision_id: revisionPair.expected_active_revision_id,
    http_targets: { tracker: { origin: 'https://tracker.example', authentication_type: 'bearer' as const, bearer_token: 'fresh' } }
  };
  let edits: SdkConfigurationChanges = changes;
  const form = {
    published: false, connection_test: false,
    resource: { kind: 'sdk', id: submittedConnector.connector_id },
    display_name: submittedConnector.name, description: submittedConnector.description,
    http_authentication: unconfiguredConnector.http_authentication,
    configured: false, values: {}, configured_secrets: [], available_actions: ['validate', 'save'], revision,
    schema: {
      type: 'object', additionalProperties: false, required: ['workspace', 'mode'],
      properties: {
        workspace: { type: 'string', title: 'Workspace', writeOnly: false, minLength: 1, maxLength: 80 },
        mode: { type: 'string', title: 'Mode', writeOnly: false, minLength: 1, maxLength: 10, enum: ['preview', 'review'] }
      }
    }
  };
  const transport: Transport = {
    request: async <T>(request: TransportRequest<T>): Promise<T> => {
      requests.push(request);
      if (!request.outputSchema) throw new Error('A response schema is required.');
      if (request.method === 'GET') {
        for (const http_authentication of [undefined, null, {}, { active_revision_id: revisionPair.expected_active_revision_id, targets: [{}] }]) {
          expect(request.outputSchema.safeParse({ ...form, http_authentication }).success).toBe(false);
        }
        for (const invalid of [
          { resource: { ...form.resource, id: crypto.randomUUID() } }, { available_actions: ['validate'] },
          { configured_secrets: ['token'] }, { revision: 1 }, { schema: { ...form.schema, additionalProperties: true } }
        ]) expect(request.outputSchema.safeParse({ ...form, ...invalid }).success).toBe(false);
        for (const change of [{ type: 'array' }, { writeOnly: true }, { default: 'bad' }, { pattern: '.*' }]) {
          const properties = { ...form.schema.properties, workspace: { ...form.schema.properties.workspace, ...change } };
          expect(request.outputSchema.safeParse({ ...form, schema: { ...form.schema, properties } }).success).toBe(false);
        }
        expect(request.outputSchema.safeParse({ ...form, published: undefined }).success).toBe(false);
        expect(request.outputSchema.safeParse({ ...form, connection_test: undefined }).success).toBe(false);
        const scalarForm = {
          ...form, configured: true, connection_test: true, values: configuration,
          schema: { ...form.schema, properties: {
            ...form.schema.properties,
            enabled: { type: 'boolean', title: 'Enabled', writeOnly: false },
            count: { type: 'integer', title: 'Count', writeOnly: false, minimum: 0, maximum: 3 },
            fraction: { type: 'number', title: 'Fraction', writeOnly: false, enum: [0.125, 0.25] }
          } }
        };
        expect(request.outputSchema.parse(scalarForm)).toMatchObject({
          configuration, connection_test: true, fields: [
            { type: 'string' }, { type: 'string' }, { type: 'boolean' },
            { type: 'integer', minimum: 0, maximum: 3 }, { type: 'number', choices: [0.125, 0.25] }
          ]
        });
        for (const invalid of [{ unknown: 'discarded' }, { enabled: 0 }, { count: 1.1 }, { count: false }, { count: 4 }, { fraction: '0.125' }]) {
          expect(request.outputSchema.safeParse({ ...scalarForm, values: { ...configuration, ...invalid } }).success).toBe(false);
        }
        return request.outputSchema.parse(form);
      }
      if (request.requestBody?.kind !== 'json') throw new Error('A validated JSON body is required.');
      const { schema, value } = request.requestBody;
      expect(request.privateSameOrigin).toBe(true);
      expect(request.expectedStatus).toBe(200);
      const command = schema.parse(value);
      expect(command).toEqual({ operation: 'save_sdk_bindings', connector_id: submittedConnector.connector_id, changes: edits });
      for (const invalid of [
        { http_targets: { tracker: null }, expected_http_versions: {} }, { expected_http_versions: { tracker: 'bad' } },
        { expected_http_versions: { ...changes.expected_http_versions, untouched: changes.expected_http_versions.tracker } },
        { expected_revision: undefined }, { expected_active_revision_id: 'invalid' }, { http_targets: undefined },
        { http_targets: { Bad: null } }, { http_targets: { tracker: { authentication_type: 'bearer' } } },
        { configuration: { workspace: [42] } }, { status: 'active' }
      ]) expect(schema.safeParse({ operation: 'save_sdk_bindings', connector_id: submittedConnector.connector_id, changes: { ...changes, ...invalid } }).success).toBe(false);
      const target = {
        connector_id: submittedConnector.connector_id, active_revision_id: changes.expected_active_revision_id,
        updated: Object.keys(edits.http_targets), removed: [], settings: edits.configuration === undefined ? 'unchanged' : 'replace'
      };
      return request.outputSchema.parse({
        interaction_id: crypto.randomUUID(), operation: 'save_sdk_bindings', mechanism: 'browser_review', target, receipt: null,
        consequences: ['Save configuration'], expires_at: '2099-01-01T00:00:00Z', status: 'pending', mutation: 'not_started', next_action: 'await_decision'
      });
    }
  };
  const api = sdkApi(transport);
  const { signal } = new AbortController();
  const path = `/admin/connectors/sdk/${submittedConnector.connector_id}/configuration`;
  await expect(api.configuration.get(submittedConnector.connector_id, signal)).resolves.toEqual({ ...unconfiguredConnector, revision });
  const batch = '/admin/action-reviews/sdk-bindings';
  await api.bindingReviews.prepare(submittedConnector.connector_id, edits, signal);
  edits = { expected_revision: revision, expected_active_revision_id: changes.expected_active_revision_id, http_targets: changes.http_targets };
  await api.bindingReviews.prepare(submittedConnector.connector_id, edits, signal);
  edits = { ...edits, configuration: {}, http_targets: {} };
  await api.bindingReviews.prepare(submittedConnector.connector_id, edits, signal);
  expect(requests.map(({ method, path, signal }) => ({ method, path, signal }))).toEqual([
    { method: 'GET', path, signal },
    ...Array.from({ length: 3 }, () => ({ method: 'POST', path: batch, signal }))
  ]);
});

test('validates OAuth2 metadata separately from Basic client credentials and author requirements', (): void => {
  const metadata = { origin: 'https://tracker.example', authentication_type: 'oauth2',
    token_endpoint: 'https://issuer.example/oauth2/token', scopes: ['read', 'files:write'] };
  const target = { target_id: 'tracker', version: revisionPair.candidate_revision_id, description: 'Records', authentication_requirement: 'oauth2',
    scopes: ['read'], authentication: metadata, token_headers: {} };
  const payload = { active_revision_id: revisionPair.expected_active_revision_id, targets: [target] };
  expect(sdkHttpAuthenticationSchema.parse(payload)).toEqual(payload);
  for (const invalid of [
    { authentication: { ...metadata, client_id: 'private' } },
    { authentication: { ...metadata, client_secret: 'private' } },
    { scopes: ['missing'] }, { token_headers: { key: 'X-Key' } }, { authentication_requirement: 'none' }
  ]) {
    expect(sdkHttpAuthenticationSchema.safeParse({ ...payload, targets: [{ ...target, ...invalid }] }).success).toBe(false);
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

test('validates HTTP authentication metadata without credentials', (): void => {
  const revision = revisionPair.expected_active_revision_id;
  const origin = 'https://tracker.example';
  const target = { target_id: 'tracker', description: 'Read tracker items.', token_headers: {}, authentication: null };
  const metadata = { origin, authentication_type: 'bearer' };
  const mapped = { ...target, version: revisionPair.candidate_revision_id, target_id: 'mapped', token_headers: { default: 'X-Key' }, authentication: { origin, authentication_type: 'header_token' } };
  const payload = {
    active_revision_id: revision,
    targets: [target, { ...target, version: revisionPair.candidate_revision_id, target_id: 'other', authentication: metadata }, mapped]
  };
  expect(sdkHttpAuthenticationSchema.parse({ ...payload, targets: [{ ...target, version: null }] }).targets[0].version).toBeUndefined();
  expect(sdkHttpAuthenticationSchema.safeParse({ ...payload, targets: [{ ...mapped, version: undefined }] }).success).toBe(false);
  expect(sdkHttpAuthenticationSchema.safeParse({ ...payload, active_revision_id: 'invalid' }).success).toBe(false);
  expect(sdkHttpAuthenticationSchema.safeParse({
    ...payload, targets: [{ ...target, authentication: { ...metadata, bearer_token: 'unexpected' } }]
  }).success).toBe(false);
  expect(sdkHttpAuthenticationSchema.safeParse({
    ...payload, targets: [{ ...mapped, authentication: { ...mapped.authentication, header_tokens: { default: 'unexpected' } } }]
  }).success).toBe(false);
  const tooMany = Object.fromEntries(Array.from({ length: 17 }, (_, i) => [`key_${i}`, `X-Key-${i}`]));
  for (const token_headers of [null, undefined, {}, { Bad: 'X-Key' }, { ['a'.repeat(65)]: 'X-Key' }, tooMany]) {
    expect(sdkHttpAuthenticationSchema.safeParse({ ...payload, targets: [{ ...mapped, token_headers }] }).success).toBe(false);
  }
  expect(sdkHttpAuthenticationSchema.parse(payload)).toStrictEqual(payload);
});

test('rejects invalid HTTP target destinations and incomplete credential sets', (): void => {
  const origin = 'https://tracker.example';
  const noAuthentication = { origin, authentication_type: 'none' };
  const bearer = { origin, authentication_type: 'bearer', bearer_token: 'abc-123=' };
  const header = { origin, authentication_type: 'header_token', header_tokens: { default: '!'.repeat(4095) + '~' } };
  expect(approvedHttpTargetSchema.parse({ ...bearer, origin: 'https://TRACKER.example/' })).toEqual(bearer);
  expect(approvedHttpTargetSchema.parse(header)).toEqual(header);
  for (const origin of ['http://tracker.example', 'https://tracker.example:443', 'https://127.0.0.1',
    'https://tracker.example/records', 'https://tracker.example?', 'https://name@tracker.example', 'https://tracker.example#']) {
    expect(approvedHttpTargetSchema.safeParse({ ...noAuthentication, origin }).success).toBe(false);
  }
  for (const token of [undefined, '', 'a b', 'a\n', '\t', 'é', '\x7f', 'a'.repeat(4097)]) {
    expect(approvedHttpTargetSchema.safeParse({ ...header, header_tokens: { default: 'ok', other: token } }).success).toBe(false);
  }
  expect(approvedHttpTargetSchema.safeParse({ ...header, bearer_token: 'unexpected' }).success).toBe(false);
  expect(approvedHttpTargetSchema.safeParse({ ...header, token_headers: { default: 'X-Other' } }).success).toBe(false);
  const slots = Object.fromEntries(Array.from({ length: 16 }, (_, i) => [`key_${i}`, 'token']));
  expect(approvedHttpTargetSchema.safeParse({ ...header, header_tokens: slots }).success).toBe(true);
  for (const header_tokens of [{}, { ...slots, extra: 'token' }, { Bad: 'token' }, { ['a'.repeat(65)]: 'token' }]) {
    expect(approvedHttpTargetSchema.safeParse({ ...header, header_tokens }).success).toBe(false);
  }
  expect(approvedHttpTargetSchema.safeParse({ ...noAuthentication, bearer_token: 'unexpected' }).success).toBe(false);
  expect(approvedHttpTargetSchema.safeParse({ ...bearer, bearer_token: undefined }).success).toBe(false);
  expect(approvedHttpTargetSchema.safeParse({ ...bearer, bearer_token: 'a b' }).success).toBe(false);
  expect(approvedHttpTargetSchema.safeParse({ ...bearer, bearer_token: 'abc\n' }).success).toBe(false);
  expect(approvedHttpTargetSchema.safeParse({ ...bearer, bearer_token: 'a'.repeat(4097) }).success).toBe(false);
});

test.each([
  [422, 'configuration_invalid'],
  [503, 'configuration_unavailable'],
  [503, 'sdk_runtime_unavailable']
] as const)('preserves only the safe failure code on SDK save: %s %s', async (status, code): Promise<void> => {
  const error = new HttpError(status, 'private', { detail: { code, message: 'private' } });
  const api = sdkApi({ request: () => Promise.reject(error) });
  await expect(api.bindingReviews.prepare(submittedConnector.connector_id, {
    configuration: {}, expected_revision: unconfiguredConnector.revision,
    expected_active_revision_id: revisionPair.expected_active_revision_id, http_targets: {}
  }, new AbortController().signal)).rejects.toMatchObject({ status, body: { detail: { code } }, statusText: '' });
});

test('checks candidate configuration with the bounded shape and shared result schema', async (): Promise<void> => {
  const { signal } = new AbortController();
  const input = { expected_revision: unconfiguredConnector.revision, configuration: { workspace: 'Unsaved', mode: 'preview', enabled: false, count: 0, rate: 0.1 } };
  const transport: Transport = {
    request: async <T>(request: TransportRequest<T>): Promise<T> => {
      expect(request).toMatchObject({
        method: 'POST', path: `/admin/connectors/sdk/${submittedConnector.connector_id}/configuration/validations`, signal
      });
      if (request.requestBody?.kind !== 'json' || !request.outputSchema) throw new Error('Input and output schemas are required.');
      const { schema, value } = request.requestBody;
      expect(schema.parse(value)).toEqual(input);
      expect(schema.safeParse({ ...input, status: 'active' }).success).toBe(false);
      expect(schema.safeParse({ ...input, expected_revision: 'stale' }).success).toBe(false);
      expect(schema.safeParse({ configuration: { workspace: Number.MAX_SAFE_INTEGER + 1 } }).success).toBe(false);
      expect(request.outputSchema.safeParse({ valid: 'yes' }).success).toBe(false);
      expect(request.outputSchema.safeParse({ valid: false, field_messages: { workspace: 42 } }).success).toBe(false);
      const rejection = { valid: false, message: 'Check settings', field_messages: { workspace: 'Unknown workspace' } };
      expect(request.outputSchema.parse(rejection)).toEqual(rejection);
      return request.outputSchema.parse({ valid: true, message: null, field_messages: null });
    }
  };
  const configuration = sdkApi(transport).configuration;
  await expect(configuration.validate('connector/id', input, signal)).rejects.toMatchObject({ direction: 'outbound' });
  await expect(configuration.validate(submittedConnector.connector_id, input, signal))
    .resolves.toStrictEqual({ valid: true, message: undefined, field_messages: undefined });
});

test('loads validated SDK runtime state', async (): Promise<void> => {
  const requests: TransportRequest<unknown>[] = [];
  const runtime: SdkConnectorRuntime = {
    supported: true, published: false, ready: true, diagnostic: 'ready', can_publish: true,
    tools: [{ operation_name: 'tool/name +', enabled: false, can_enable: true, invocation_mode: 'direct', policy_revision: 0 }]
  };
  const transport: Transport = {
    request: async <T>(request: TransportRequest<T>): Promise<T> => {
      requests.push(request);
      if (!request.outputSchema) throw new Error('A response schema is required.');
      expect(request.outputSchema.safeParse({ ...runtime, diagnostic: undefined }).success).toBe(false);
      expect(request.outputSchema.safeParse({ ...runtime, diagnostic: 'unknown' }).success).toBe(false);
      expect(request.outputSchema.safeParse({ ...runtime, tools: [{ ...runtime.tools[0], invocation_mode: undefined }] }).success).toBe(false);
      expect(request.outputSchema.safeParse({ ...runtime, tools: [{ ...runtime.tools[0], policy_revision: -1 }] }).success).toBe(false);
      return request.outputSchema.parse(runtime);
    }
  };
  const api = sdkApi(transport);
  const { signal } = new AbortController();
  await expect(api.getRuntime('connector/id', signal)).resolves.toEqual(runtime);
  const root = '/admin/connectors/sdk/connector%2Fid';
  expect(requests.map(({ method, path, signal }) => ({ method, path, signal }))).toEqual([
    { method: 'GET', path: `${root}/runtime`, signal }
  ]);
});

test('reads exact SDK revision metadata and submits the same strict pair and signal to inspect and apply', async (): Promise<void> => {
  const root = '/admin/connectors/sdk/connector%2Fid/revision';
  const { signal } = new AbortController();
  const requests: TransportRequest<unknown>[] = [];
  const active = { active_revision_id: availableRevision.active_revision_id };
  const responses = new Map([
    [root, active], [`${root}/status`, availableRevision], [`${root}/inspect`, revisionReport], [`${root}/apply`, revisionReceipt]
  ]);

  const route = sdkApi({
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
      expect(request.privateSameOrigin || request.redirect === 'error').toBe(true);
      return Promise.reject(new HttpError(409, token, { detail: { code: 'sdk_revision_apply_state_changed', input: token }, token }));
    }
  };
  const api = sdkApi(transport);
  const { signal } = new AbortController();
  const id = submittedConnector.connector_id;
  const binding = { origin: 'https://tracker.example', authentication_type: 'bearer' as const, bearer_token: token };
  const expected = { status: 409, statusText: '', body: { detail: { code: 'sdk_revision_apply_state_changed' } } };
  await expect(api.applyRevision(id, {
    ...revisionPair, review_id: revisionDependencies.review_id, http_authentication: { tracker: binding }
  }, signal)).rejects.toMatchObject(expected);
  await expect(api.bindingReviews.prepare(id, {
    configuration: {}, expected_revision: unconfiguredConnector.revision,
    expected_active_revision_id: revisionPair.expected_active_revision_id, http_targets: { tracker: binding }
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
  const route = sdkApi({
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
  expect(sdkRevisionReportSchema.parse({ ...revisionReport, dependencies: null }).dependencies).toBeUndefined();
  const target = revisionDependencies.targets[0];
  for (const invalid of [
    { review_id: 'F'.repeat(64) }, { review_id: 'a'.repeat(63) }, { raw_http: undefined },
    { targets: [target, target] }, { targets: [{ ...target, bearer_token: 'secret' }] },
    { targets: [{ ...target, action: 'retain', authentication_type: null, origin: null }] }
  ]) {
    expect(sdkRevisionReportSchema.safeParse({ ...revisionReport, dependencies: { ...revisionDependencies, ...invalid } }).success).toBe(false);
  }
});

test('decodes an unchanged schema that rejects the saved configuration as a blocked revision report', (): void => {
  const report = sdkRevisionReportSchema.parse(unchangedRejectedRevisionReport);
  expect(report.configuration).toEqual({ schema_changed: false, saved_configuration: 'rejected' });
  expect(report.blockers).toEqual([{ code: 'saved_configuration_rejected', operation_name: undefined }]);
  expect(sdkRevisionReportSchema.safeParse({
    ...unchangedRejectedRevisionReport,
    blockers: [{ code: 'ask_policy', operation_name: 'lookup' }]
  }).success).toBe(false);
});

test('decodes an unblocked revision report that adds a tool', (): void => {
  const report: typeof revisionReport = {
    ...revisionReport,
    tools: { added: ['new_tool'], removed: [], changed: [] }
  };
  expect(sdkRevisionReportSchema.parse(report)).toEqual(report);
});

test('rejects malformed or undisclosed revision evidence instead of treating it as success', async (): Promise<void> => {
  let payload: unknown;
  const route = sdkApi({
    request: async <T>(request: TransportRequest<T>): Promise<T> => {
      if (!request.outputSchema) throw new Error('Expected validated response');
      return request.outputSchema.parse(payload);
    }
  });
  const { signal } = new AbortController();
  const id = submittedConnector.connector_id;
  payload = { ...availableRevision, authoring_enabled: false, installation: pendingInstallation };
  await expect(route.getRevisionStatus(id, signal)).resolves.toStrictEqual(payload);
  payload = { ...availableRevision, published: false, authoring_enabled: false, installation: pendingInstallation };
  await expect(route.getRevisionStatus(id, signal)).resolves.toStrictEqual(payload);
  payload = { ...availableRevision, installation: { ...pendingInstallation, delivery_status: 'failed' } };
  await expect(route.getRevisionStatus(id, signal)).rejects.toThrow();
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
