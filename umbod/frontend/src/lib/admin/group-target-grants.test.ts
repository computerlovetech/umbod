import { expect, it, vi } from 'vitest';
import { AdminApi } from './infrastructure/admin-api';
import { InMemoryPublicConfigurationProvider } from './infrastructure/public-configuration';
import { browserTransport } from './infrastructure/transport';
import type { GroupConnectorPatch, GroupExposurePatch, GroupFilesystemPatch, GroupSkillPatch, GroupTargetGrants } from './permission-targets';
import { RecordingTransport } from './recording-transport.test-support';

const target = { kind: 'group', target_id: 'a'.repeat(32) };
const recipient = { target, group_id: ' A / B+C ' };
const path = `/admin/permissions/targets/group/${target.target_id}`;
const id = '28e5381a-5e82-4caa-a404-67139d683335';
const ref = { connector_id: 'reports', capability_kind: 'tool', capability_key: ' read ' } as const;
const skill = { source_id: id, name: 'review' };
const item = { ...skill, source_label: 'Team', description: 'Review issues', granted: true };
const provider = {
  name: 'filesystem', key: 'internal:filesystem', display_name: 'Filesystem', modes: ['direct', 'deferred'],
  group_overrides: true, default_mode: 'direct', mode: 'deferred', revision: 3
};
const connectorPatch: GroupConnectorPatch = {
  operation: 'patch_connectors', connectors: [{ connector_id: 'mail', permission_status: 'disabled' }],
  capabilities: [{ ...ref, permission_status: 'enabled' }],
  exposures: [{ connector_id: 'reports', mode: 'code_mode', expected_revision: 1 }]
};
const skillPatch: GroupSkillPatch = { operation: 'revoke', resource: { kind: 'skill', ...skill }, action: 'use' };
const filesystemPatch: GroupFilesystemPatch = {
  operation: 'set_namespace_access', resource: { kind: 'filesystem_namespace', namespace_id: id }, access: 'none', expected_revision: 4
};
const exposurePatch: GroupExposurePatch = { provider_key: provider.key, expected_revision: 3, mode: 'inherit' };

function client(fetch: typeof globalThis.fetch): GroupTargetGrants {
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' });
  return new AdminApi(browserTransport({ fetch, configuration })).permissionTargets;
}

it('addresses every group variant by immutable instance and preserves the exact group name and grants', async (): Promise<void> => {
  const connectors = { ...recipient, connectors: ['mail'], direct: [ref] };
  const skills = { ...recipient, items: [item], can_edit: false };
  const filesystem = {
    ...recipient, can_edit: true,
    namespaces: [{ namespace_id: id, root_node_id: 'abcdef00-1234-4321-9abc-123456789012', name: 'Team', description: '', direct: 'read', revision: 4 }],
    nodes: [{ resource: { kind: 'filesystem_node', node_id: id, issuer: 'owner', scope: 'recursive' }, action: 'share' }]
  };
  const exposure = { ...recipient, providers: [provider], overrides: [{ provider_key: 'connector:reports', mode: 'direct' }] };
  const transport = new RecordingTransport([connectors, skills, filesystem, exposure]);
  const api: GroupTargetGrants = new AdminApi(transport).permissionTargets;
  const { signal } = new AbortController();
  await expect(api.groupConnectors(recipient, signal)).resolves.toEqual(connectors);
  await expect(api.groupSkills(recipient, signal)).resolves.toEqual(skills);
  await expect(api.groupFilesystem(recipient, signal)).resolves.toEqual(filesystem);
  await expect(api.groupExposure(recipient, signal)).resolves.toEqual(exposure);
  await api.patchGroupConnectors(recipient, connectorPatch, signal);
  await api.patchGroupSkill(recipient, skillPatch, signal);
  await api.patchGroupFilesystem(recipient, filesystemPatch, signal);
  await api.patchGroupExposure(recipient, exposurePatch, signal);
  const resources = ['connector-grants', 'skill-grants', 'filesystem-grants', 'tool-exposure'];
  const changes = [connectorPatch, skillPatch, filesystemPatch, exposurePatch];
  expect(transport.requests).toMatchObject([
    ...resources.map((resource) => ({ method: 'GET', path: `${path}/${resource}`, signal })),
    ...resources.map((resource, index) => ({
      method: 'PATCH', path: `${path}/${resource}`, signal, expectedStatus: 204, redirect: 'error',
      requestBody: { kind: 'json', value: changes[index] }
    }))
  ]);
});

it.each([
  { group_id: recipient.group_id.trim() }, { target: { ...target, kind: 'agent' } },
  { target: { ...target, target_id: 'b'.repeat(32) } }, { items: [{ ...item, skill_md: 'secret' }] },
  { items: [item, item] }, { can_edit: 'true' }
])('rejects mismatched recipients and malformed catalogues %#', async (change: object): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json({ ...recipient, items: [item], can_edit: true, ...change }));
  await expect(client(fetch).groupSkills(recipient)).rejects.toMatchObject({ direction: 'inbound' });
});

it.each([
  [provider, provider], [{ ...provider, key: 'internal:other' }], [{ ...provider, modes: ['direct', 'direct'] }],
  [{ ...provider, mode: 'code_mode' }], [{ ...provider, group_overrides: false }], [{ ...provider, groups: {} }]
])('rejects inconsistent or unscoped built-in exposure %#', async (...providers: unknown[]): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json({ ...recipient, providers, overrides: [] }));
  await expect(client(fetch).groupExposure(recipient)).rejects.toMatchObject({ direction: 'inbound' });
});

it('rejects grants for a different administration variant even when the target matches', async (): Promise<void> => {
  const snapshot = { target, revision: 1, direct: [ref], inherited: [] };
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json(snapshot));
  await expect(client(fetch).groupConnectors(recipient)).rejects.toMatchObject({ direction: 'inbound' });
});

it('blocks invalid recipients, empty or duplicate batches and unscoped policy changes before transport', async (): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>();
  const api = client(fetch);
  const failure = { direction: 'outbound' };
  const invalid = { ...recipient, target: { ...target, target_id: recipient.group_id } };
  await expect(api.groupConnectors({ ...recipient, group_id: ' ' })).rejects.toMatchObject(failure);
  await expect(api.patchGroupSkill(invalid, skillPatch)).rejects.toMatchObject(failure);
  await expect(api.patchGroupConnectors(recipient, { operation: 'patch_connectors', connectors: [], capabilities: [] })).rejects.toMatchObject(failure);
  const duplicates = connectorPatch.capabilities.concat(connectorPatch.capabilities);
  await expect(api.patchGroupConnectors(recipient, { ...connectorPatch, capabilities: duplicates })).rejects.toMatchObject(failure);
  const policy = { ...filesystemPatch, groups: [] };
  await expect(api.patchGroupFilesystem(recipient, policy)).rejects.toMatchObject(failure);
  await expect(api.patchGroupExposure(recipient, { ...exposurePatch, provider_key: 'connector:reports' })).rejects.toMatchObject(failure);
  expect(fetch).not.toHaveBeenCalled();
});

it('sends only the scoped change and accepts an empty 204, not a 200', async (): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValueOnce(new Response(null, { status: 204 })).mockResolvedValueOnce(Response.json({}));
  const api = client(fetch);
  const selected = { ...recipient, group_id: 'b'.repeat(32) };
  await expect(api.patchGroupExposure(selected, exposurePatch)).resolves.toBeUndefined();
  expect(fetch).toHaveBeenCalledExactlyOnceWith(`/api${path}/tool-exposure`, expect.objectContaining({
    method: 'PATCH', headers: { 'X-Umbod-Web-Request': '1', 'content-type': 'application/json' }, body: JSON.stringify(exposurePatch)
  }));
  await expect(api.patchGroupExposure(selected, exposurePatch)).rejects.toThrow('Expected HTTP 204, received 200');
});

it.each(['group_instance_changed', 'publication_not_current'])('preserves %s without retrying', async (code: string): Promise<void> => {
  const body = { detail: { code } };
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json(body, { status: 409 }));
  await expect(client(fetch).patchGroupSkill(recipient, skillPatch)).rejects.toMatchObject({ name: 'HttpError', status: 409, body });
  expect(fetch).toHaveBeenCalledTimes(1);
});
