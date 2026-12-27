import { describe, expect, test } from 'vitest';
import { exposureResponseSchema, setToolExposureSchema, ToolExposureConflictError, ToolExposureRejectedError, type Exposure, type SetToolExposure } from './tool-exposure';
import type { CapabilityPatch, ConnectorCapabilities } from './capability-contract';
import { CapabilityDescriptionConflictError } from './capability-descriptions';
import { loadCatalogs } from './capability-views';
import { AdminApi } from './infrastructure/admin-api';
import { HttpError, SchemaValidationError, type Transport, type TransportRequest } from './infrastructure/transport';
import { submittedConnector } from './sdk-connectors/fixtures.test-support';

class CapabilityTransport implements Transport {
  readonly requests: TransportRequest<unknown>[] = [];
  constructor(private readonly responses: unknown[]) {}

  request<T>(request: TransportRequest<T>): Promise<T> {
    this.requests.push(request);
    if (request.body !== undefined) {
      if (!request.inputSchema) throw new Error('Missing capability input schema');
      request.inputSchema.parse(request.body);
    }
    const value = this.responses.shift();
    if (value instanceof Error) return Promise.reject(value);
    if (!request.outputSchema) throw new Error('Missing capability output schema');
    return request.outputSchema.parseAsync(value);
  }
}

const downstream = { connector_kind: 'downstream_mcp', connector_id: 'a b' } as const;
const tool = {
  name: 'run', title: 'Run', description: 'Run a query', input_schema: { type: 'object' }, output_schema: null,
  activation_status: 'enabled', invocation_mode: 'ask', policy_revision: 4
};
const tools = { tools: [tool], tools_status: 'available', discovered_at: null };
const description = {
  ...downstream, base_description: 'Run queries', effective_description: 'Run queries', override: { state: 'system' as const, revision: 3 }
};
const catalogs = { ...tools, prompts: [], resources: [] };
const patch: CapabilityPatch = { operations: [
  { operation: 'set_capability_activation', capability_kind: 'tool', capability_key: 'run', activation_status: 'enabled' },
  { operation: 'set_capability_invocation_policy', capability_kind: 'tool', capability_key: 'run', mode: 'ask', expected_revision: 3 }
] };

describe('tool exposure', () => {
  const groups = Object.fromEntries(['__proto__', 'constructor', 'toString', 'a + b/?'].map((id) =>
    [id, { mode: 'code_mode' as const }]));
  const exposure: Exposure = { revision: 3, policy: { mode: 'deferred', groups } };
  const command: SetToolExposure = { operation: 'set_tool_exposure', expected_revision: 2, policy: exposure.policy };
  const conflict = new HttpError(409, 'Conflict', { detail: { code: 'tool_exposure_revision_conflict', current: exposure } });

  const provider = {
    name: 'future+tools', key: 'internal:future+tools', display_name: 'Future tools',
    modes: ['deferred', 'code_mode'], group_overrides: true
  };

  test('uses the catalogue name for isolated exposure reads and writes', async (): Promise<void> => {
    const transport = new CapabilityTransport([{ providers: [provider] }, { exposure }, { exposure }, conflict, { exposure, enabled: true }]);
    const catalogue = new AdminApi(transport).internalProviders;
    const { signal } = new AbortController();
    const providers = await catalogue.list(signal);
    expect(providers).toEqual([provider]);
    const api = catalogue.exposure(providers[0]);
    expect(await api.read(signal)).toEqual(exposure);
    expect(await api.save(command, signal, 'instance-a')).toEqual(exposure);
    const base = '/admin/system-settings/internal-providers';
    const path = base + '/future%2Btools/exposure';
    expect(transport.requests).toMatchObject([
      { method: 'GET', path: base, signal },
      { method: 'GET', path, signal }, { method: 'PATCH', path, body: command, signal, conditionalHeaders: { 'Group-Instance': 'instance-a' } }
    ]);
    await expect(api.save(command, signal, 'instance-a')).rejects.toBeInstanceOf(ToolExposureConflictError);
    await expect(api.read(signal)).rejects.toThrow();
  });

  test('rejects invalid provider identities and capabilities', async (): Promise<void> => {
    const invalid = [
      [provider, provider], [{ ...provider, key: 'internal:other' }], [{ ...provider, name: '..', key: 'internal:..' }],
      [{ ...provider, modes: [] }], [{ ...provider, modes: ['other'] }], [{ ...provider, modes: ['direct', 'direct'] }],
      [{ ...provider, display_name: ' ' }], [{ ...provider, group_overrides: 'true' }]
    ];
    for (const providers of invalid) {
      const catalogue = new AdminApi(new CapabilityTransport([{ providers }])).internalProviders;
      await expect(catalogue.list(new AbortController().signal)).rejects.toThrow();
    }
  });

  test('rejects unadvertised modes and group overrides in both directions', async (): Promise<void> => {
    const transport = new CapabilityTransport([{ providers: [{ ...provider, group_overrides: false }] }, { exposure }]);
    const catalogue = new AdminApi(transport).internalProviders;
    const { signal } = new AbortController();
    const api = catalogue.exposure((await catalogue.list(signal))[0]);
    await expect(api.read(signal)).rejects.toThrow();
    await expect(api.save(command, signal, 'instance-a')).rejects.toThrow();
    await expect(api.save({ ...command, policy: { mode: 'direct', groups: {} } }, signal, 'instance-a')).rejects.toThrow();
  });

  test('maps built-in provider policy rejections', async (): Promise<void> => {
    const rejection = new HttpError(422, 'Invalid', { detail: { code: 'direct_tools_required' } });
    const transport = new CapabilityTransport([{ providers: [provider] }, rejection]);
    const catalogue = new AdminApi(transport).internalProviders;
    const { signal } = new AbortController();
    const api = catalogue.exposure((await catalogue.list(signal))[0]);
    await expect(api.save(command, signal, 'instance-a')).rejects.toBeInstanceOf(ToolExposureRejectedError);
  });

  test('rejects invalid built-in exposure rules and revisions in both directions', (): void => {
    for (const policy of [
      { ...exposure.policy, extra: true }, { ...exposure.policy, mode: 'hidden' },
      { discovery: 'direct', code_mode: false, groups: {} }, { ...exposure.policy, code_mode: true },
      { ...exposure.policy, groups: [] }, { ...exposure.policy, groups: { '': groups.constructor } },
      { ...exposure.policy, groups: { ['__proto__']: { mode: 'hidden' } } }
    ]) {
      expect(exposureResponseSchema.safeParse({ exposure: { ...exposure, policy } }).success).toBe(false);
      expect(setToolExposureSchema.safeParse({ ...command, policy }).success).toBe(false);
    }
    expect(setToolExposureSchema.safeParse({ ...command, expected_revision: -1 }).success).toBe(false);
  });
});

describe('shared connector capabilities', () => {
  test('loads downstream metadata, activations and policy without reading configuration', async (): Promise<void> => {
    const transport = new CapabilityTransport([{ ...downstream, ...catalogs }]);
    const result = await loadCatalogs(new AdminApi(transport).capabilities, 'downstream_mcp', 'a b');
    expect(result.catalog.tools).toEqual([tool]);
    expect(result.invocationPolicies).toEqual([{ tool_id: 'run', mode: 'ask', revision: 4 }]);
    expect(transport.requests.map(({ path }) => path)).toEqual([
      '/admin/connectors/downstream_mcp/a%20b/capabilities?include=tools&include=prompts&include=resources'
    ]);
  });

  test('uses the same repeated selection on GET and PATCH and preserves raw SDK IDs and abort signals', async (): Promise<void> => {
    const id = submittedConnector.connector_id;
    const sdk = { connector_id: id, connector_kind: 'sdk' };
    const response = { ...sdk, ...catalogs, description: { ...description, ...sdk } };
    const transport = new CapabilityTransport([response, response]);
    const api: ConnectorCapabilities = new AdminApi(transport).capabilities;
    const { signal } = new AbortController();
    const selection = ['tools', 'prompts', 'resources', 'description'] as const;
    expect(await api.get('sdk', id, selection, signal)).toEqual(response);
    expect(await api.patch('sdk', id, patch, selection, signal)).toEqual(response);
    const path = `/admin/connectors/sdk/${id}/capabilities?include=tools&include=prompts&include=resources&include=description`;
    expect(transport.requests).toMatchObject([{ method: 'GET', path, signal }, { method: 'PATCH', path, signal, body: patch }]);
    await expect(api.get('sdk', 'sdk:' + id)).rejects.toBeInstanceOf(SchemaValidationError);
    await expect(api.get('downstream_mcp', 'a b', ['tools', 'tools'])).rejects.toBeInstanceOf(SchemaValidationError);
    expect(transport.requests).toHaveLength(2);
  });

  test('defaults to all applicable sections and rejects permissions and invalid revision operations', async (): Promise<void> => {
    const response = { ...downstream, ...catalogs, description };
    const transport = new CapabilityTransport([response]);
    const api = new AdminApi(transport).capabilities;
    expect(await api.patch('downstream_mcp', 'a b', patch)).toEqual(response);
    expect(transport.requests[0].path).toBe('/admin/connectors/downstream_mcp/a%20b/capabilities');
    const schema = transport.requests[0].inputSchema;
    expect(schema?.safeParse({ operations: [{ operation: 'set_tool_exposure', expected_revision: 0, policy: { mode: 'direct', groups: {} } }] }).success).toBe(false);
    expect(schema?.safeParse({ operations: [{ operation: 'update_group_permissions', group_id: 'staff' }] }).success).toBe(false);
    expect(schema?.safeParse({ operations: [{ ...patch.operations[1], expected_revision: -1 }] }).success).toBe(false);
    expect(schema?.safeParse({ operations: [patch.operations[0], patch.operations[0]] }).success).toBe(false);
  });

  test('does not accept missing sections, other identities, leaked fields or partial tool metadata', async (): Promise<void> => {
    const payload = { ...downstream, ...tools };
    const transport = new CapabilityTransport([payload]);
    await new AdminApi(transport).capabilities.get('downstream_mcp', 'a b', ['tools']);
    const schema = transport.requests[0].outputSchema;
    for (const invalid of [
      downstream, { ...payload, connector_id: 'different' }, { ...payload, connector_kind: 'sdk' },
      { ...payload, description }, { ...payload, bearer_token: 'secret' }, { ...downstream, tools: [], discovered_at: null },
      { ...payload, tools: [{ ...tool, policy_revision: -1 }] }, { ...payload, tools: [{ ...tool, output_schema: [] }] },
      { ...payload, tools: [{ ...tool, activation_status: undefined }] }
    ]) expect(schema?.safeParse(invalid).success).toBe(false);
  });

  test('decodes description conflicts, preserves policy conflicts and accepts unavailable SDK tools', async (): Promise<void> => {
    const current = new HttpError(409, 'Conflict', { detail: { code: 'capability_description_revision_conflict', current: description } });
    const policies = new HttpError(409, 'Conflict', { code: 'invocation_policy_revision_conflict', conflicts: [] });
    const id = submittedConnector.connector_id;
    const sdk = { connector_kind: 'sdk', connector_id: id };
    const unavailable = { ...sdk, prompts: [], resources: [], tools_status: 'unavailable', tools: [], discovered_at: null, description: { ...description, ...sdk } };
    const transport = new CapabilityTransport([current, policies, unavailable]);
    const api = new AdminApi(transport).capabilities;
    await expect(api.patch('downstream_mcp', 'a b', { operations: [
      { operation: 'use_system_capability_description', expected_revision: 2 }
    ] }, ['description'])).rejects.toEqual(new CapabilityDescriptionConflictError(description));
    await expect(api.patch('downstream_mcp', 'shared', patch, ['tools'])).rejects.toBe(policies);
    expect(await api.get('sdk', id)).toEqual(unavailable);
  });
});
