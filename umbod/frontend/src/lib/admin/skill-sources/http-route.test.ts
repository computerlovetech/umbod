import { describe, expect, it, vi } from 'vitest';
import { AdminApi } from '../infrastructure/admin-api';
import { InMemoryPublicConfigurationProvider } from '../infrastructure/public-configuration';
import {
  browserTransport, HttpError, SchemaValidationError, type Transport, type TransportRequest
} from '../infrastructure/transport';
import type { ReplaceSkillSource, SkillSource, SkillSourceDefinition } from './domain/schemas';
import { githubDescriptor } from './in-memory.test-support.js';
import type { SkillSources } from './port';
import type { SkillSourceSync } from './sync-port.js';
import { previewCandidate } from './sync.test-support.js';

const path = '/admin/skill-sources';
const id = '7c029b45-66f9-4bf1-8c8a-77c1bb5ff153';
const definition: SkillSourceDefinition = {
  name: 'Team skills', type: 'github',
  config: { repository_url: 'https://github.com/acme/skills', ref: 'main', directory: '.', access: { type: 'public' } }
};
const saved: SkillSource = { ...definition, id, configuration_version: 1 };
const updated: SkillSourceDefinition = {
  ...definition,
  config: { ...definition.config, access: { type: 'github_app', connection_id: 'team-app' } }
};
const replacement: ReplaceSkillSource = { ...updated, expected_configuration_version: 1 };

const discovery = { type: 'github', supported_operations: ['validate', 'create', 'replace', 'delete', 'sync'], configuration_schema: {
  type: 'object', additionalProperties: false,
  required: ['repository_url', 'ref', 'directory', 'access'],
  properties: {
    repository_url: { type: 'string', format: 'uri', maxLength: 256, description: 'HTTPS github.com repository URL, without a .git suffix.' },
    ref: { type: 'string', minLength: 1, maxLength: 255 },
    directory: { type: 'string', minLength: 1, maxLength: 1024 },
    access: { oneOf: [
      { type: 'object', additionalProperties: false, required: ['type'], properties: { type: { type: 'string', const: 'public' } } },
      {
        type: 'object', additionalProperties: false, required: ['type', 'connection_id'],
        properties: {
          type: { type: 'string', const: 'github_app' },
          connection_id: { type: 'string', pattern: '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$' }
        }
      }
    ] }
  }
}};
const schema = discovery.configuration_schema;
const future = { ...saved, type: 'future', id: '00000000-0000-4000-8000-000000000003' };

class RecordingTransport implements Transport {
  readonly requests: TransportRequest<unknown>[] = [];

  constructor(private readonly responses: readonly unknown[]) {}

  request<T>(request: TransportRequest<T>): Promise<T> {
    const response = this.responses[this.requests.length];
    this.requests.push(request);
    if (request.outputSchema === undefined) return Promise.reject(new Error('Expected an output schema'));
    return request.outputSchema.parseAsync(response);
  }
}

function browserClient(response: Response): { api: SkillSources & SkillSourceSync; fetch: ReturnType<typeof vi.fn<typeof globalThis.fetch>> } {
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(response);
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' });
  return { api: new AdminApi(browserTransport({ fetch, configuration })).skillSources, fetch };
}

describe('skill source setup HTTP adapter', (): void => {
  const setupId = 'c0d0a723-7c47-4a05-b7ec-330486d7b421';
  const base = `/admin/skill-source-setups/${setupId}`;
  const pending = {
    setup_id: setupId, status: 'waiting_for_user', expires_at: '2030-10-20T12:00:00+00:00',
    proposal: { action: 'update', source_id: id, expected_configuration_version: 1, source: definition }
  };
  const signal = new AbortController().signal;

  it('uses private status, approval and cancellation routes without including target or revision in the body', async (): Promise<void> => {
    const confirmed = { setup_id: setupId, status: 'saved', source_id: id, configuration_version: 2 };
    const cancelled = { setup_id: setupId, status: 'cancelled' };
    const transport = new RecordingTransport([pending, confirmed, cancelled]);
    const api = new AdminApi(transport).skillSourceSetups;
    await expect(api.status(setupId, signal)).resolves.toEqual(pending);
    await expect(api.approve(setupId, { source: updated }, signal)).resolves.toEqual(confirmed);
    await expect(api.cancel(setupId, signal)).resolves.toEqual(cancelled);
    expect(transport.requests.map(({ method, path, requestBody, privateSameOrigin }) => [
      method, path, privateSameOrigin, requestBody?.kind === 'json' ? requestBody.schema.parse(requestBody.value) : undefined
    ])).toEqual([
      ['GET', base, true, undefined], ['POST', `${base}/approve`, true, { source: updated }], ['POST', `${base}/cancel`, true, {}]
    ]);
  });

  it('rejects invalid IDs and unreviewed fields before dispatch and mismatched or unsupported responses on receipt', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json({ ...pending, setup_id: id }))
      .mockResolvedValueOnce(Response.json({ ...pending, proposal: { action: 'create', source: future } }));
    const api = new AdminApi(browserTransport({ fetch })).skillSourceSetups;
    const command = { source: updated, private_key: 'unexpected' };
    await expect(api.status('..', signal)).rejects.toMatchObject({ direction: 'outbound' });
    await expect(api.approve(setupId, command, signal)).rejects.toMatchObject({ direction: 'outbound' });
    expect(fetch).not.toHaveBeenCalled();
    await expect(api.status(setupId, signal)).rejects.toMatchObject({ direction: 'inbound' });
    await expect(api.status(setupId, signal)).rejects.toMatchObject({ direction: 'inbound' });
    expect(fetch).toHaveBeenCalledWith(`/api${base}`, expect.objectContaining({ cache: 'no-store', redirect: 'error', mode: 'same-origin' }));
  });
});

describe('skill sources HTTP adapter', (): void => {
  it('discovers, lists, reads, creates and replaces source configuration through the admin transport', async (): Promise<void> => {
    const replaced: SkillSource = { ...updated, id, configuration_version: 2 };
    const transport = new RecordingTransport([{ items: [discovery] }, { items: [saved] }, saved, saved, replaced]);
    const api = new AdminApi(transport).skillSources;

    await expect(api.listTypes()).resolves.toEqual([githubDescriptor()]);
    const { signal } = new AbortController();
    await expect(api.list(signal)).resolves.toEqual([saved]);
    expect(transport.requests[1]?.signal).toBe(signal);
    await expect(api.get(id)).resolves.toEqual(saved);
    await expect(api.create(definition)).resolves.toEqual(saved);
    await expect(api.replace(id, replacement)).resolves.toEqual(replaced);

    expect(transport.requests.map(({ method, path, requestBody }) => [
      method, path, requestBody?.kind === 'json' ? requestBody.schema.parse(requestBody.value) : undefined
    ])).toEqual([
      ['GET', '/admin/skill-source-types', undefined], ['GET', path, undefined], ['GET', `${path}/${id}`, undefined],
      ['POST', path, definition], ['PUT', `${path}/${id}`, replacement]
    ]);
  });

  it('ignores future types, operations, annotations and additional access choices', async (): Promise<void> => {
    const access = { oneOf: [
      { properties: { type: { const: 'future' } } },
      { type: 'object', required: ['type'], properties: { type: { type: 'string', enum: ['another'] } } },
      ...schema.properties.access.oneOf
    ].reverse() };
    const github = {
      ...discovery, supported_operations: [...discovery.supported_operations, 'future'],
      configuration_schema: { ...schema, title: 'Source', properties: { ...schema.properties, access, optional: {} } }
    };
    const { api } = browserClient(Response.json({ items: [{ type: 'other' }, github], total: 2 }));
    await expect(api.listTypes()).resolves.toEqual([githubDescriptor()]);
  });

  it.each([
    { type: 'github' }, { type: ' ' }, { ...discovery, supported_operations: [42] },
    { ...discovery, configuration_schema: { ...schema, required: ['access'] } },
    { ...discovery, configuration_schema: { ...schema, properties: { ...schema.properties, ref: { type: 'number' } } } },
    { ...discovery, configuration_schema: { ...schema, properties: { ...schema.properties, access: { oneOf: [] } } } }
  ])('rejects invalid discovery %#', async (descriptor): Promise<void> => {
    const { api } = browserClient(Response.json({ items: [descriptor] }));
    await expect(api.listTypes()).rejects.toMatchObject({ direction: 'inbound' });
  });

  it.each([{ required: [...schema.required, 'other'] }, { allOf: [{}] }])(
    'marks additional mandatory constraints incompatible %#', async (constraints): Promise<void> => {
      const github = { ...discovery, configuration_schema: { ...schema, ...constraints } };
      const { api } = browserClient(Response.json({ items: [github] }));
      await expect(api.listTypes()).resolves.toEqual([{ ...githubDescriptor(), compatibleConfiguration: false }]);
    });

  it('discards unknown configuration and nested metadata while retaining recognized rows', async (): Promise<void> => {
    const github = { ...saved, extra: true, config: { ...saved.config, extra: true, access: { type: 'public', extra: true } } };
    const { api } = browserClient(Response.json({ items: [github, future], total: 2 }));
    await expect(api.list()).resolves.toEqual([saved, {
      type: 'unsupported', provider: 'future', name: future.name, id: future.id, configuration_version: 1
    }]);
  });

  it.each([
    { ...future, type: ' ' }, { ...future, config: [] }, { ...future, id: 'invalid' },
    { ...future, configuration_version: Number.MAX_SAFE_INTEGER + 1 },
    { ...saved, config: { ...saved.config, access: { type: 'private' } } },
    { ...saved, config: { ...saved.config, access: { type: 'github_app' } } }
  ])('fails malformed mixed lists instead of downgrading an invalid source %#', async (item): Promise<void> => {
    const { api } = browserClient(Response.json({ items: [saved, item] }));
    await expect(api.list()).rejects.toMatchObject({ direction: 'inbound' });
  });

  it('never confirms an unknown detail or write response', async (): Promise<void> => {
    await expect(browserClient(Response.json(future)).api.get(id)).rejects.toMatchObject({ direction: 'inbound' });
    await expect(browserClient(Response.json(future)).api.replace(id, replacement)).rejects.toMatchObject({ direction: 'inbound' });
    await expect(browserClient(Response.json(future, { status: 201 })).api.create(definition)).rejects.toMatchObject({ direction: 'inbound' });
  });

  it('rejects nested outbound metadata before sending', async (): Promise<void> => {
    const { api, fetch } = browserClient(Response.json(saved));
    const access = { ...definition.config.access, extra: true };
    await expect(api.create({ ...definition, config: { ...definition.config, access } })).rejects.toMatchObject({ direction: 'outbound' });
    expect(fetch).not.toHaveBeenCalled();
  });

  it('checks a configuration without sending a create request', async (): Promise<void> => {
    const transport = new RecordingTransport([true]);
    const api = new AdminApi(transport).skillSources;

    const { signal } = new AbortController();
    await expect(api.validate(definition, signal)).resolves.toBeUndefined();
    expect(transport.requests[0]?.signal).toBe(signal);
    expect(transport.requests.map(({ method, path, expectedStatus, requestBody }) => [
      method, path, expectedStatus, requestBody?.kind === 'json' ? requestBody.schema.parse(requestBody.value) : undefined
    ])).toEqual([['POST', `${path}/validate`, 200, definition]]);
    const malformed = browserClient(Response.json(false));
    await expect(malformed.api.validate(definition, signal)).rejects.toMatchObject({ direction: 'inbound' });
  });

  it('gets sync status, validates the preview request, and publishes a candidate without a body', async (): Promise<void> => {
    const status = { configuration_version: 1, published: { kind: 'unpublished' } };
    const published = { kind: 'published', configuration_version: 1, publication_version: 1, commit_id: previewCandidate.commit_id, skill_count: 1 };
    const transport = new RecordingTransport([status, previewCandidate, published]);
    const api = new AdminApi(transport).skillSources;
    const command = { expected_configuration_version: 1 };

    await expect(api.getSyncStatus(id)).resolves.toEqual(status);
    await expect(api.preview(id, command)).resolves.toEqual(previewCandidate);
    await expect(api.publish(id, previewCandidate.candidate_id)).resolves.toEqual(published);

    const syncPath = `${path}/${id}/sync`;
    expect(transport.requests.map(({ method, path, requestBody }) => [
      method, path, requestBody?.kind === 'json' ? requestBody.schema.parse(requestBody.value) : requestBody?.kind
    ])).toEqual([
      ['GET', syncPath, undefined],
      ['POST', `${syncPath}/previews`, command],
      ['POST', `${syncPath}/previews/${previewCandidate.candidate_id}/publish`, 'absent']
    ]);
  });

  it('rejects invalid sync input before sending and invalid preview responses on receipt', async (): Promise<void> => {
    const { api, fetch } = browserClient(Response.json({ ...previewCandidate, checked_at: 'yesterday' }));
    await expect(api.publish(id, '..')).rejects.toMatchObject({ direction: 'outbound' });
    await expect(api.preview(id, { expected_configuration_version: 0 })).rejects.toMatchObject({ direction: 'outbound' });
    expect(fetch).not.toHaveBeenCalled();

    await expect(api.preview(id, { expected_configuration_version: 1 })).rejects.toMatchObject({ direction: 'inbound' });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it('deletes the expected revision with an empty conditional request and requires HTTP 204', async (): Promise<void> => {
    const { api, fetch } = browserClient(new Response(null, { status: 204 }));
    const command = { expected_configuration_version: 2 };
    await expect(api.delete(id, command)).resolves.toBeUndefined();
    expect(fetch).toHaveBeenCalledExactlyOnceWith(`/api${path}/${id}?expected_configuration_version=2`, expect.objectContaining({
      method: 'DELETE', credentials: 'same-origin', headers: { 'X-Umbod-Web-Request': '1' }
    }));
    expect(fetch.mock.calls[0]?.[1]?.body).toBeUndefined();

    const unexpected = browserClient(Response.json(saved));
    await expect(unexpected.api.delete(id, command)).rejects.toThrow('Expected HTTP 204');
  });

  it('uses the existing same-origin admin boundary for creation', async (): Promise<void> => {
    const { api, fetch } = browserClient(Response.json(saved, { status: 201 }));
    await expect(api.create(definition)).resolves.toEqual(saved);
    expect(fetch).toHaveBeenCalledExactlyOnceWith(`/api${path}`, expect.objectContaining({
      method: 'POST', credentials: 'same-origin', headers: { 'X-Umbod-Web-Request': '1', 'content-type': 'application/json' }
    }));
  });

  it('rejects invalid IDs, GitHub URLs and unsafe revision numbers before reaching the network', async (): Promise<void> => {
    const { api, fetch } = browserClient(Response.json(saved));
    await expect(api.delete('..', { expected_configuration_version: 1 })).rejects.toMatchObject({ direction: 'outbound' });
    await expect(api.delete(id, { expected_configuration_version: 0 })).rejects.toMatchObject({ direction: 'outbound' });
    await expect(api.get('..')).rejects.toMatchObject({ direction: 'outbound' });
    await expect(api.create({ ...definition, config: { ...definition.config, repository_url: 'https://github.com/acme/skills.git' } }))
      .rejects.toMatchObject({ direction: 'outbound' });
    await expect(api.replace(id, { ...replacement, expected_configuration_version: Number.MAX_SAFE_INTEGER + 1 }))
      .rejects.toMatchObject({ direction: 'outbound' });
    expect(fetch).not.toHaveBeenCalled();
  });

  it('preserves server-provided names without applying browser trimming to the inventory', async (): Promise<void> => {
    const source = { ...saved, name: '\uFEFF' };
    const { api } = browserClient(Response.json({ items: [source] }));
    await expect(api.list()).resolves.toEqual([source]);
  });

  it('rejects a malformed source list rather than showing it as empty', async (): Promise<void> => {
    const { api } = browserClient(Response.json({ items: [{ ...saved, configuration_version: 0 }] }));
    await expect(api.list()).rejects.toBeInstanceOf(SchemaValidationError);
  });

  it('preserves the version conflict without pretending the replacement succeeded', async (): Promise<void> => {
    const body = { detail: { code: 'skill_source_version_conflict', current_configuration_version: 2 } };
    const { api } = browserClient(Response.json(body, { status: 409 }));
    const result = api.replace(id, replacement);
    await expect(result).rejects.toBeInstanceOf(HttpError);
    await expect(result).rejects.toMatchObject({ status: 409, body });
  });
});
