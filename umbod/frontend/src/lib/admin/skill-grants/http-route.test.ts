import { expect, it, vi } from 'vitest';
import { AdminApi } from '../infrastructure/admin-api.js';
import { InMemoryPublicConfigurationProvider } from '../infrastructure/public-configuration.js';
import { browserTransport } from '../infrastructure/transport.js';
import type { GroupSkillGrants } from './port.js';

const group = 'engineering/team+ops Å';

function client(response: unknown): { api: GroupSkillGrants; fetch: ReturnType<typeof vi.fn<typeof globalThis.fetch>> } {
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json(response));
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' });
  return { api: new AdminApi(browserTransport({ fetch, configuration })).skillGrants, fetch };
}

it('loads the exact group over the shared admin transport with cancellation', async (): Promise<void> => {
  const data = { group_id: group, items: [] };
  const { api, fetch } = client(data);
  const { signal } = new AbortController();
  await expect(api.listForGroup(group, signal)).resolves.toEqual(data);
  expect(fetch).toHaveBeenCalledExactlyOnceWith(
    '/api/admin/permissions/skill-grants?group_id=engineering%2Fteam%2Bops+%C3%85',
    expect.objectContaining({ method: 'GET', signal })
  );
});

it('preserves a group ID that JavaScript trim would erase', async (): Promise<void> => {
  const opaqueId = '\uFEFF';
  const data = { group_id: opaqueId, items: [] };
  const { api, fetch } = client(data);
  await expect(api.listForGroup(opaqueId, new AbortController().signal)).resolves.toEqual(data);
  expect(fetch).toHaveBeenCalledWith('/api/admin/permissions/skill-grants?group_id=%EF%BB%BF', expect.anything());
});

it('rejects invalid group selections before contacting the backend', async (): Promise<void> => {
  const { api, fetch } = client({ group_id: group, items: [] });
  await expect(api.listForGroup('   ', new AbortController().signal)).rejects.toMatchObject({ direction: 'outbound' });
  expect(fetch).not.toHaveBeenCalled();
});

it('rejects responses that expose the skill body', async (): Promise<void> => {
  const { api } = client({
    group_id: group,
    items: [{
      source_id: '28e5381a-5e82-4caa-a404-67139d683335', source_label: 'Team skills',
      name: 'review', description: 'Review a change.', granted: true, skill_md: '# Review'
    }]
  });
  await expect(api.listForGroup(group, new AbortController().signal)).rejects.toMatchObject({ direction: 'inbound' });
});
