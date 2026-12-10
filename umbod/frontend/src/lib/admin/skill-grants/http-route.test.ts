import { expect, it, vi } from 'vitest';
import { AdminApi } from '../infrastructure/admin-api.js';
import { InMemoryPublicConfigurationProvider } from '../infrastructure/public-configuration.js';
import { browserTransport } from '../infrastructure/transport.js';
import type { GroupSkillGrants } from './port.js';

const group = 'engineering/team+ops Å';
const sourceId = '28e5381a-5e82-4caa-a404-67139d683335';
const groupInstance = 'instance-v1:opaque';

function client(response: Response): { api: GroupSkillGrants; fetch: ReturnType<typeof vi.fn<typeof globalThis.fetch>> } {
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(response);
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' });
  return { api: new AdminApi(browserTransport({ fetch, configuration })).skillGrants, fetch };
}

it('loads the exact group and its instance over the shared admin transport with cancellation', async (): Promise<void> => {
  const data = { group_id: group, items: [] };
  const { api, fetch } = client(Response.json(data, { headers: { 'Group-Instance': groupInstance } }));
  const { signal } = new AbortController();
  await expect(api.listForGroup(group, signal)).resolves.toEqual({ ...data, groupInstance });
  expect(fetch).toHaveBeenCalledExactlyOnceWith(
    '/api/admin/permissions/skill-grants?group_id=engineering%2Fteam%2Bops+%C3%85',
    expect.objectContaining({ method: 'GET', signal })
  );
});

it('preserves a group ID that JavaScript trim would erase and allows a missing instance', async (): Promise<void> => {
  const opaqueId = '\uFEFF';
  const data = { group_id: opaqueId, items: [] };
  const { api, fetch } = client(Response.json(data));
  await expect(api.listForGroup(opaqueId, new AbortController().signal)).resolves.toEqual({ ...data, groupInstance: null });
  expect(fetch).toHaveBeenCalledWith('/api/admin/permissions/skill-grants?group_id=%EF%BB%BF', expect.anything());
});

it('rejects invalid group selections before contacting the backend', async (): Promise<void> => {
  const { api, fetch } = client(Response.json({ group_id: group, items: [] }));
  await expect(api.listForGroup('   ', new AbortController().signal)).rejects.toMatchObject({ direction: 'outbound' });
  expect(fetch).not.toHaveBeenCalled();
});

it('rejects responses that expose the skill body', async (): Promise<void> => {
  const { api } = client(Response.json({
    group_id: group,
    items: [{ source_id: sourceId, source_label: 'Team skills', name: 'review', description: 'Review a change.', granted: true, skill_md: '# Review' }]
  }));
  await expect(api.listForGroup(group, new AbortController().signal)).rejects.toMatchObject({ direction: 'inbound' });
});

it.each(['', 'first, second', 'first,second'])('preserves catalogue data but cannot assign with header %j', async (header): Promise<void> => {
  const data = { group_id: group, items: [] };
  const { api } = client(Response.json(data, { headers: { 'Group-Instance': header } }));
  await expect(api.listForGroup(group, new AbortController().signal)).resolves.toEqual({ ...data, groupInstance: null });
});

it.each(['grant', 'revoke'] as const)('sends an exact %s through the shared PATCH with the group instance', async (operation): Promise<void> => {
  const data = { group_id: group, items: [] };
  const { api, fetch } = client(new Response(null, { status: 204 }));
  fetch.mockResolvedValueOnce(Response.json(data, { headers: { 'Group-Instance': groupInstance } }));
  const { signal } = new AbortController();
  const catalogue = await api.listForGroup(group, signal);
  if (!catalogue.groupInstance) throw new Error('Expected the catalogue’s opaque group instance');
  await expect(api.change(group, catalogue.groupInstance, { operation, sourceId, name: 'review' }, signal)).resolves.toBe('applied');
  expect(fetch).toHaveBeenNthCalledWith(2, '/api/admin/permissions/group-grants?group_id=engineering%2Fteam%2Bops+%C3%85', expect.objectContaining({
    method: 'PATCH', signal, credentials: 'same-origin', redirect: 'error',
    headers: { 'Group-Instance': groupInstance, 'X-Umbod-Web-Request': '1', 'content-type': 'application/json' },
    body: JSON.stringify({ operation, resource: { kind: 'skill', source_id: sourceId, name: 'review' }, action: 'use' })
  }));
  expect(fetch).toHaveBeenCalledTimes(2);
});

it.each([
  { instance: 'first,second', name: 'review' },
  { instance: groupInstance, name: 'not a skill name' }
])('rejects invalid mutation inputs before sending PATCH', async ({ instance, name }): Promise<void> => {
  const { api, fetch } = client(new Response(null, { status: 204 }));
  await expect(api.change(group, instance, { operation: 'grant', sourceId, name }, new AbortController().signal)).rejects.toMatchObject({ direction: 'outbound' });
  expect(fetch).not.toHaveBeenCalled();
});

it.each(['group_instance_changed', 'publication_not_current'])('reports %s without retrying the mutation', async (code): Promise<void> => {
  const { api, fetch } = client(Response.json({ detail: { code } }, { status: 409 }));
  await expect(api.change(group, groupInstance, { operation: 'grant', sourceId, name: 'review' }, new AbortController().signal)).resolves.toBe(code);
  expect(fetch).toHaveBeenCalledTimes(1);
});

it.each([
  { status: 401, code: 'unauthorized', error: { name: 'AuthenticationRequiredError' } },
  { status: 403, code: 'forbidden', error: { status: 403 } },
  { status: 409, code: 'other_conflict', error: { status: 409 } }
])('preserves distinct HTTP $status errors from the shared PATCH', async ({ status, code, error }): Promise<void> => {
  const { api } = client(Response.json({ detail: { code } }, { status }));
  await expect(api.change(group, groupInstance, { operation: 'grant', sourceId, name: 'review' }, new AbortController().signal)).rejects.toMatchObject(error);
});
