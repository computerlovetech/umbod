import { afterEach, expect, it, vi } from 'vitest';
import { publicConfigurationProvider } from '#lib/admin/infrastructure/public-configuration.js';
import { load } from './+page';

afterEach((): void => { vi.restoreAllMocks(); });

it('loads agent memberships from the complete ordered group catalogue', async (): Promise<void> => {
  vi.spyOn(publicConfigurationProvider, 'get').mockResolvedValue({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp', filesystemPreviewMaxBytes: 257 });
  const groups = Array.from({ length: 201 }, (_, index) => ({
    group_id: index === 200 ? 'A / B+C' : index.toString(16).padStart(32, '0'),
    instance_id: (index + 1).toString(16).padStart(32, '0'),
    label: `Team ${index}`, description: '', revision: 3
  }));
  const fetch = vi.fn<typeof globalThis.fetch>((url): Promise<Response> =>
    Promise.resolve(Response.json(url === '/api/admin/groups' ? { groups } : []))
  );
  await expect(load({ fetch, parent: vi.fn() } as never)).resolves.toEqual({ agents: [], groups });
  expect(fetch.mock.calls.map(([url]) => url).sort()).toEqual(['/api/admin/groups', '/api/admin/tokens/agents']);
});
