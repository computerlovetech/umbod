import { describe, expect, it, vi } from 'vitest';
import type { CapabilityRef } from './connector-grants';
import { replaceTargetFilesystemGrantsSchema } from './permission-targets';
import type { ExposureOperation, ExposureOverride, PermissionTargets, TargetExposureView } from './permission-targets';
import { AdminApi } from './infrastructure/admin-api';
import { InMemoryPublicConfigurationProvider } from './infrastructure/public-configuration';
import { browserTransport } from './infrastructure/transport';
import { RecordingTransport } from './recording-transport.test-support';

const target = { kind: 'service_test', target_id: 'a'.repeat(32) };
const path = `/admin/permissions/targets/${target.kind}/${target.target_id}/connector-grants`;
const ref: CapabilityRef = { connector_id: 'reports', capability_kind: 'tool', capability_key: ' read ' };
const source = { group_id: ' Release Team ', instance_id: 'c'.repeat(32), capabilities: [ref] };
const view = { target, revision: 0, direct: [], inherited: [source] };

function client(fetch: typeof globalThis.fetch): PermissionTargets {
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' });
  return new AdminApi(browserTransport({ fetch, configuration })).permissionTargets;
}

function respondingWith(payload: unknown): PermissionTargets {
  return client((): Promise<Response> => Promise.resolve(Response.json(payload)));
}

describe('permission target catalogue', (): void => {
  const filesystem = { domain: 'filesystem', requires_opt_in: false };
  const groupPolicy = { kind: 'group', administration: 'group_instance', domains: [filesystem] };
  const servicePolicy = {
    kind: target.kind, administration: 'replacement',
    domains: [filesystem, { domain: 'skills', requires_opt_in: true }]
  };

  it('reads policies without requesting a recipient or inferring edit access', async (): Promise<void> => {
    const catalogue = { targets: [groupPolicy, servicePolicy] };
    const transport = new RecordingTransport([catalogue]);
    await expect(new AdminApi(transport).permissionTargets.catalogue()).resolves.toEqual(catalogue);
    expect(transport.requests).toMatchObject([{ method: 'GET', path: '/admin/permissions/targets' }]);
    expect(transport.requests[0].requestBody).toBeUndefined();
  });

  it.each([
    { targets: [servicePolicy], credentials: [] },
    { targets: [servicePolicy, servicePolicy] },
    { targets: [{ ...servicePolicy, can_edit: true }] },
    { targets: [{ ...servicePolicy, kind: '../' }] },
    { targets: [{ ...servicePolicy, administration: 'unknown' }] },
    { targets: [{ ...servicePolicy, kind: 'group' }] },
    { targets: [{ ...groupPolicy, kind: 'other' }] },
    { targets: [{ ...groupPolicy, domains: [{ ...filesystem, requires_opt_in: true }] }] },
    { targets: [{ ...servicePolicy, domains: [] }] },
    { targets: [{ ...servicePolicy, domains: [filesystem, filesystem] }] },
    { targets: [{ ...servicePolicy, domains: [{ ...filesystem, requires_opt_in: 'false' }] }] },
    { targets: [{ ...servicePolicy, domains: [{ ...filesystem, can_edit: true }] }] },
    { targets: [{ ...servicePolicy, domains: [{ ...filesystem, domain: 'messaging' }] }] },
    { targets: [{ ...servicePolicy, domains: [{ ...filesystem, domain: 'tool_exposure' }] }] },
    { targets: [{ ...servicePolicy, domains: [{ domain: 'connectors', requires_opt_in: true }] }] }
  ])('rejects invalid catalogue data %#', async (payload: unknown): Promise<void> => {
    const api = client(vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json(payload)));
    await expect(api.catalogue()).rejects.toMatchObject({ direction: 'inbound' });
  });
});

describe('connector grant permissions', (): void => {
  it('reads inherited assignments and replaces only the direct set', async (): Promise<void> => {
    const replacement = { expected_revision: 0, direct: [ref] };
    const saved = { ...view, revision: 1, direct: replacement.direct };
    const transport = new RecordingTransport([view, saved]);
    const api = new AdminApi(transport).permissionTargets;

    await expect(api.connectorGrants(target)).resolves.toEqual(view);
    await expect(api.replaceConnectorGrants(target, replacement)).resolves.toEqual(saved);
    expect(transport.requests.map(({ method, path, requestBody }) => [
      method, path, requestBody?.kind === 'json' ? requestBody.value : undefined
    ])).toEqual([['GET', path, undefined], ['PUT', path, replacement]]);
  });

  it('blocks invalid targets, duplicate refs and forged inherited grants before fetch', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    const api = client(fetch);
    const forged = { expected_revision: 0, direct: [], inherited: [] };
    await expect(api.connectorGrants({ ...target, kind: '../' })).rejects.toMatchObject({ direction: 'outbound' });
    await expect(api.replaceConnectorGrants(target, forged)).rejects.toMatchObject({ direction: 'outbound' });
    await expect(api.replaceConnectorGrants(target, { expected_revision: 0, direct: [ref, ref] }))
      .rejects.toMatchObject({ direction: 'outbound' });
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each([
    { ...view, target: { ...target, kind: 'agent' } },
    { ...view, target: { ...target, target_id: 'b'.repeat(32) } },
    { ...view, credential_id: 'b'.repeat(32) },
    { ...view, inherited: [source, source] },
    { ...view, direct: [{ ...ref, capability_kind: 'connector' }] }
  ])('rejects invalid grant responses', async (payload: unknown): Promise<void> => {
    const api = respondingWith(payload);
    await expect(api.connectorGrants(target)).rejects.toMatchObject({ direction: 'inbound' });
    await expect(api.replaceConnectorGrants(target, { expected_revision: 0, direct: [] })).rejects.toMatchObject({ direction: 'inbound' });
  });
});

const skillPath = `/admin/permissions/targets/${target.kind}/${target.target_id}/skill-grants`;
const skill = { source_id: '12345678-9abc-4def-8123-456789abcdef', name: 'review' };
const item = { ...skill, source_label: 'Team', description: 'Review issues' };
const group = { group_id: source.group_id, instance_id: source.instance_id, skills: [skill] };
const etag = 'a'.repeat(64);
const skillView = {
  target, etag, enabled: false, requires_opt_in: true, can_edit: true,
  items: [item], direct: [], inherited: [group], effective: []
};
const replacement = { expected_etag: etag, enabled: true, direct: [skill] };

describe('managed filesystem grants', (): void => {
  const namespace_id = skill.source_id;
  const assignment = { namespace_id, access: 'read' as const };
  const input = { expected_etag: etag, enabled: false, node_shares_enabled: true, direct: [assignment] };
  const inherited = { group_id: source.group_id, instance_id: source.instance_id, access: 'read_write' };
  const row = {
    namespace_id, root_node_id: 'abcdef00-1234-4321-9abc-123456789012', name: 'Reports', description: '',
    direct: 'none', inherited: [inherited], effective: 'none'
  };
  const files = { target, etag, enabled: false, node_share_control: true, node_shares_enabled: false, requires_opt_in: true, can_edit: true, namespaces: [row] };

  it('uses the exact typed target for reads and full replacements', async (): Promise<void> => {
    const route = `/admin/permissions/targets/${target.kind}/${target.target_id}/filesystem-grants`;
    const saved = { ...files, node_share_control: false, node_shares_enabled: true, etag: 'b'.repeat(64), namespaces: [{ ...row, direct: 'read' }] };
    const transport = new RecordingTransport([files, saved]);
    const api = new AdminApi(transport).permissionTargets;
    await expect(api.filesystemGrants(target)).resolves.toEqual(files);
    await expect(api.replaceFilesystemGrants(target, input)).resolves.toEqual(saved);
    expect(transport.requests).toMatchObject([
      { method: 'GET', path: route },
      { method: 'PUT', path: route, requestBody: { kind: 'json', value: input } }
    ]);
  });

  it('preserves an ungated read-only filesystem view', async (): Promise<void> => {
    const ungated = {
      ...files, enabled: true, requires_opt_in: false, can_edit: false,
      namespaces: [{ ...row, effective: 'read_write' }]
    };
    const api = new AdminApi(new RecordingTransport([ungated])).permissionTargets;
    await expect(api.filesystemGrants(target)).resolves.toEqual(ungated);
  });

  it.each([undefined, null, 'false', 1])('rejects invalid share activation %s in replacements', (value: unknown): void => {
    const result = replaceTargetFilesystemGrantsSchema.safeParse({ ...input, node_shares_enabled: value });
    expect(result.error?.issues).toMatchObject([{ code: 'invalid_type', path: ['node_shares_enabled'] }]);
  });

  it('rejects duplicate or forged assignments before fetch', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    const api = client(fetch);
    for (const invalid of [
      { ...input, requires_opt_in: false },
      { ...input, node_share_control: true },
      { ...input, direct: [assignment, assignment] },
      { ...input, direct: [{ ...assignment, namespace_id: namespace_id.toUpperCase() }] },
      { ...input, direct: [{ ...assignment, root_node_id: row.root_node_id }] },
      { ...input, inherited: [inherited] }
    ]) {
      await expect(api.replaceFilesystemGrants(target, invalid)).rejects.toMatchObject({ direction: 'outbound' });
    }
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each([
    { target: { ...target, kind: 'agent' } },
    { target: { ...target, target_id: 'b'.repeat(32) } },
    { namespaces: [row, row] },
    { namespaces: [{ ...row, inherited: [inherited, inherited] }] },
    { namespaces: [{ ...row, root_node_id: row.root_node_id.toUpperCase() }] },
    { enabled: true },
    { node_share_control: undefined },
    { node_share_control: 'true' },
    { node_share_control: false, node_shares_enabled: false },
    { node_shares_enabled: undefined },
    { node_shares_enabled: null },
    { node_shares_enabled: 'false' },
    { node_shares_enabled: 1 },
    { requires_opt_in: undefined },
    { requires_opt_in: 'true' },
    { requires_opt_in: false },
    { can_edit: 'true' }
  ])('rejects inconsistent snapshots on reads and writes', async (change: object): Promise<void> => {
    const api = respondingWith({ ...files, ...change });
    await expect(api.filesystemGrants(target)).rejects.toMatchObject({ direction: 'inbound' });
    await expect(api.replaceFilesystemGrants(target, input)).rejects.toMatchObject({ direction: 'inbound' });
  });
});

describe('managed tool exposure', (): void => {
  const provider_key = 'connector:sdk:12345678-9abc-4def-8123-456789abcdef';
  const override: ExposureOverride = { provider_key, mode: 'deferred' };
  const input = { expected_etag: etag, enabled: false, overrides: [override] };
  const operation: ExposureOperation = {
    operation: ' read ', direct_grant: true, mode: 'direct', source: 'groups',
    groups: [{ group_id: source.group_id, instance_id: source.instance_id, mode: 'direct', inherited_default: false }]
  };
  const exposure: TargetExposureView = {
    target, etag, enabled: false, requires_opt_in: true, can_edit: true, overrides: [],
    providers: [{
      provider_key, display_name: 'Reports', available: true, direct_only: false,
      default_mode: 'code_mode', operations: [operation]
    }]
  };
  const [provider] = exposure.providers;

  it('reads exact evidence and stages a full replacement without enabling', async (): Promise<void> => {
    const route = `/admin/permissions/targets/${target.kind}/${target.target_id}/tool-exposure`;
    const staged = { ...exposure, etag: 'b'.repeat(64), overrides: input.overrides };
    const transport = new RecordingTransport([exposure, staged]);
    const api = new AdminApi(transport).permissionTargets;

    await expect(api.toolExposure(target)).resolves.toEqual(exposure);
    await expect(api.replaceToolExposure(target, input)).resolves.toEqual(staged);
    expect(transport.requests).toMatchObject([
      { method: 'GET', path: route },
      { method: 'PUT', path: route, requestBody: { kind: 'json', value: input } }
    ]);
  });

  it('accepts evidence in server code point order, not UTF-16 code unit order', async (): Promise<void> => {
    const groups = ['Team Ａ', 'Team 🚀'].map((group_id, index) => ({
      ...operation.groups[0], group_id, instance_id: String(index).repeat(32)
    }));
    const payload = { ...exposure, providers: [{ ...provider, operations: [{ ...operation, groups }] }] };
    const api = client(vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json(payload)));
    await expect(api.toolExposure(target)).resolves.toEqual(payload);
  });

  it('preserves reset-only choices and accepts a response with the provider removed', async (): Promise<void> => {
    const unavailable = { ...provider, display_name: provider_key, available: false, operations: [] };
    const before = { ...exposure, overrides: [override], providers: [unavailable] };
    const after = { ...exposure, etag: 'b'.repeat(64), providers: [] };
    const api = new AdminApi(new RecordingTransport([before, after])).permissionTargets;
    await expect(api.toolExposure(target)).resolves.toEqual(before);
    await expect(api.replaceToolExposure(target, { ...input, overrides: [] })).resolves.toEqual(after);
  });

  it('blocks forged evidence, invalid providers and duplicate choices before fetch', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    const api = client(fetch);
    for (const invalid of [
      { ...input, providers: [provider] },
      { ...input, expected_etag: etag.toUpperCase() },
      { ...input, overrides: [override, override] },
      { ...input, overrides: [{ ...override, provider_key: 'internal:filesystem' }] },
      { ...input, overrides: [{ ...override, provider_key: 'connector:*' }] }
    ]) {
      await expect(api.replaceToolExposure(target, invalid)).rejects.toMatchObject({ direction: 'outbound' });
    }
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each([
    { target: { ...target, kind: 'agent' } },
    { target: { ...target, target_id: 'b'.repeat(32) } },
    { requires_opt_in: false },
    { providers: [provider, provider] },
    { overrides: [override], providers: [] },
    { overrides: [override], providers: [{ ...provider, available: false, operations: [] }] },
    { providers: [{ ...provider, available: false }] },
    { providers: [{ ...provider, operations: [operation, operation] }] },
    { providers: [{ ...provider, operations: [{ ...operation, credential_id: 'private' }] }] },
    { providers: [{ ...provider, operations: [{ ...operation, groups: [...operation.groups, ...operation.groups] }] }] },
    { providers: [{ ...provider, operations: [{ ...operation, source: 'unknown' }] }] }
  ])('rejects inconsistent exposure responses', async (change: object): Promise<void> => {
    const api = respondingWith({ ...exposure, ...change });
    await expect(api.toolExposure(target)).rejects.toMatchObject({ direction: 'inbound' });
    await expect(api.replaceToolExposure(target, input)).rejects.toMatchObject({ direction: 'inbound' });
  });
});

describe('managed skill grants', (): void => {
  it('preserves a read-only skill view', async (): Promise<void> => {
    const api = new AdminApi(new RecordingTransport([{ ...skillView, can_edit: false }])).permissionTargets;
    await expect(api.skillGrants(target)).resolves.toMatchObject({ can_edit: false });
  });

  it('sends the gate and direct assignments together and returns the server view', async (): Promise<void> => {
    const saved = { ...skillView, etag: 'b'.repeat(64), enabled: true, direct: [skill], effective: [skill] };
    const transport = new RecordingTransport([skillView, saved]);
    const api = new AdminApi(transport).permissionTargets;

    await expect(api.skillGrants(target)).resolves.toEqual(skillView);
    await expect(api.replaceSkillGrants(target, replacement)).resolves.toEqual(saved);
    expect(transport.requests).toMatchObject([
      { method: 'GET', path: skillPath },
      { method: 'PUT', path: skillPath, requestBody: { kind: 'json', value: replacement } }
    ]);
  });

  it('rejects invalid targets and forged or malformed writes before transport', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    const api = client(fetch);
    const invalidTarget = { ...target, target_id: 'A'.repeat(32) };
    await expect(api.skillGrants(invalidTarget)).rejects.toMatchObject({ direction: 'outbound' });
    for (const invalid of [
      { ...replacement, target },
      { ...replacement, can_edit: true },
      { ...replacement, expected_etag: etag.toUpperCase() },
      { ...replacement, direct: [skill, skill] },
      { ...replacement, direct: [{ ...skill, source_id: skill.source_id.toUpperCase() }] }
    ]) {
      await expect(api.replaceSkillGrants(target, invalid)).rejects.toMatchObject({ direction: 'outbound' });
    }
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each([
    { ...skillView, target: { ...target, kind: 'agent' } },
    { ...skillView, target: { ...target, target_id: 'b'.repeat(32) } },
    { ...skillView, etag: 'short' },
    { ...skillView, enabled: 1 },
    { ...skillView, requires_opt_in: false },
    { ...skillView, can_edit: undefined },
    { ...skillView, can_edit: "false" },
    { ...skillView, items: [item, { ...item, description: 'Duplicate identity' }] },
    { ...skillView, inherited: [group, { ...group, group_id: 'other' }] },
    { ...skillView, inherited: [{ ...group, skills: [skill, skill] }] },
    { ...skillView, items: [{ ...item, granted: false }] }
  ])('rejects inconsistent skill responses', async (payload: unknown): Promise<void> => {
    const api = respondingWith(payload);
    await expect(api.skillGrants(target)).rejects.toMatchObject({ direction: 'inbound' });
    await expect(api.replaceSkillGrants(target, replacement)).rejects.toMatchObject({ direction: 'inbound' });
  });
});
