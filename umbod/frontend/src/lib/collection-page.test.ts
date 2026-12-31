import { describe, expect, it, vi } from 'vitest';
import { InMemoryGroupCatalogue } from './admin/groups/in-memory';
import { AdminApi } from './admin/infrastructure/admin-api';
import { InMemoryPublicConfigurationProvider } from './admin/infrastructure/public-configuration';
import { browserTransport, type Transport } from './admin/infrastructure/transport';
import { InMemorySkillSources, storedSkillSource } from './admin/skill-sources/in-memory.test-support';
import type { CollectionPage, PageRequest } from './collection-page';
import { filesystemFixture, rootId } from './files/fixtures.test-support';
import { FilesApi } from './files/infrastructure/files-api';
import { InMemoryFilesApi } from './files/infrastructure/in-memory-api.test-support';

const group = { instance_id: 'a'.repeat(32), group_id: 'team', label: 'Team', description: '', revision: 1 };
const source = storedSkillSource();
const more = { next_cursor: 'Next_1-A', has_more: true };
const last = { next_cursor: null, has_more: false };
const invalid = { detail: { code: 'validation_error', issues: [{ path: 'query.cursor', code: 'invalid_cursor' }] } };

interface Collection {
  list(): Promise<readonly unknown[]>;
  listPage(request: PageRequest, signal?: AbortSignal): Promise<CollectionPage<unknown>>;
}

interface Route {
  path: string;
  key: string;
  item: unknown;
  open(this: void, transport: Transport): Collection;
}

const routes: Route[] = [
  {
    path: '/admin/groups', key: 'groups', item: group,
    open: (transport): Collection => new AdminApi(transport).groups
  },
  {
    path: '/admin/skill-sources', key: 'items', item: source,
    open: (transport): Collection => new AdminApi(transport).skillSources
  },
  {
    path: '/me/filesystem/shared-with-me', key: 'nodes', item: filesystemFixture[2],
    open(transport): Collection {
      const { filesystem } = new FilesApi(transport);
      return { list: filesystem.listSharedWithMe, listPage: filesystem.listSharedWithMePage };
    }
  },
  {
    path: `/me/filesystem/nodes/${rootId}/children`, key: 'nodes', item: filesystemFixture[1],
    open(transport): Collection {
      const { filesystem } = new FilesApi(transport);
      return {
        list: () => filesystem.listChildren(rootId),
        listPage: (request, signal) => filesystem.listChildrenPage(rootId, request, signal)
      };
    }
  }
];

function client(fetch: typeof globalThis.fetch): Transport {
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' });
  return browserTransport({ configuration, fetch });
}

describe.each(routes)('$path', ({ path, key, item, open }): void => {
  it('keeps complete lists unbounded and requests one page at a time', async (): Promise<void> => {
    const complete = Array.from({ length: 201 }, (_, index): unknown => item === group
      ? { ...group, group_id: String(index), instance_id: index.toString(16).padStart(32, '0') }
      : item);
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json({ [key]: complete }))
      .mockResolvedValueOnce(Response.json({ items: [item], page: { ...more, future: true }, extra: true }))
      .mockResolvedValueOnce(Response.json({ items: [item], page: last }));
    const api = open(client(fetch));
    const { signal } = new AbortController();
    await expect(api.list()).resolves.toEqual(complete);
    await expect(api.listPage({ page_size: 1 }, signal)).resolves.toEqual({ items: [item], page: more });
    await expect(api.listPage({ page_size: 1, cursor: more.next_cursor }, signal)).resolves.toEqual({ items: [item], page: last });
    expect(fetch.mock.calls.map(([url, init]) => [url, init?.method, init?.signal])).toEqual([
      ['/api' + path, 'GET', undefined],
      ['/api' + path + '?page_size=1', 'GET', signal],
      ['/api' + path + '?page_size=1&cursor=Next_1-A', 'GET', signal]
    ]);
  });

  it('never accepts a page as a complete list or a malformed page item', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>()
      .mockResolvedValueOnce(Response.json({ items: [item], page: last }))
      .mockResolvedValueOnce(Response.json({ items: [{}], page: last }));
    const api = open(client(fetch));
    await expect(api.list()).rejects.toMatchObject({ direction: 'inbound' });
    await expect(api.listPage({ page_size: 1 })).rejects.toMatchObject({ direction: 'inbound' });
  });

  it('rejects invalid requests locally and propagates invalidation without retry', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json(invalid, { status: 422 }));
    const api = open(client(fetch));
    await expect(api.listPage({ page_size: 0 })).rejects.toMatchObject({ direction: 'outbound' });
    expect(fetch).not.toHaveBeenCalled();
    await expect(api.listPage({ page_size: 200, cursor: 'expired' })).rejects.toMatchObject({ status: 422, body: invalid });
    expect(fetch).toHaveBeenCalledOnce();
  });
});

it.each([
  { page_size: 201 }, { page_size: 1.2 }, { page_size: NaN }, { page_size: 1, extra: true },
  ...['', 'a/b', 'a\n', 'x'.repeat(257)].map((cursor) => ({ page_size: 1, cursor }))
])('blocks malformed query %j before transport', async (request): Promise<void> => {
  const send = vi.fn();
  const transport: Transport = { request: send };
  await expect(new AdminApi(transport).groups.listPage(request)).rejects.toMatchObject({ direction: 'outbound' });
  expect(send).not.toHaveBeenCalled();
});

it.each([
  { items: [group] }, { items: [group], page: {} },
  { items: [group], page: { has_more: false } }, { items: [group], page: { next_cursor: null } },
  { items: [group], page: { ...last, has_more: true } }, { items: [group], page: { ...more, has_more: false } },
  { items: [group, group], page: { ...more, next_cursor: 'bad+' } },
  { items: [group, group], page: { ...more, next_cursor: 'current' } },
  { items: [group], page: more }, { items: [group, group, group], page: last }, { items: [], page: last }
])('rejects malformed continuation %#', async (response): Promise<void> => {
  const api = new AdminApi(client(() => Promise.resolve(Response.json(response))));
  await expect(api.groups.listPage({ page_size: 2, cursor: 'current' })).rejects.toMatchObject({ direction: 'inbound' });
});

it('accepts empty first pages and rejects invalid parent identifiers before I/O', async (): Promise<void> => {
  const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(Response.json({ items: [], page: last }));
  const { filesystem } = new FilesApi(client(fetch));
  await expect(filesystem.listChildrenPage('invalid', { page_size: 1 })).rejects.toMatchObject({ direction: 'outbound' });
  expect(fetch).not.toHaveBeenCalled();
  await expect(filesystem.listChildrenPage(rootId, { page_size: 1 })).resolves.toEqual({ items: [], page: last });
});

it('keeps unsupported providers visible without exposing configuration', async (): Promise<void> => {
  const items = [{ ...source, type: 'future', config: { secret: true } }];
  const api = new AdminApi(client(() => Promise.resolve(Response.json({ items, page: last }))));
  await expect(api.skillSources.listPage({ page_size: 2 })).resolves.toEqual({
    items: [{ id: source.id, configuration_version: 1, name: source.name, type: 'unsupported', provider: 'future' }],
    page: last
  });
});

it('continues in-memory reads and invalidates cursors on visible changes', async (): Promise<void> => {
  const api = new InMemoryGroupCatalogue([group]);
  await api.create({ group_id: 'other', label: 'Other', description: '' });
  const first = await api.listPage({ page_size: 1 });
  const cursor = first.page.next_cursor;
  expect.assert(cursor);
  const next = await api.listPage({ page_size: 1, cursor });
  expect([...first.items, ...next.items]).toEqual(await api.list());
  expect(next.page).toEqual(last);
  await api.update({ group_id: 'other', label: 'Updated', description: '', expected_revision: 1 });
  await expect(api.listPage({ page_size: 1, cursor })).rejects.toMatchObject({ status: 422, body: invalid });
});

it('returns empty or short final pages through the other in-memory ports', async (): Promise<void> => {
  const { filesystem } = new InMemoryFilesApi(rootId, filesystemFixture);
  const request = { page_size: 2 };
  await expect(filesystem.listSharedWithMePage(request)).resolves.toEqual({ items: [], page: last });
  await expect(filesystem.listChildrenPage(rootId, request)).resolves.toEqual({ items: [filesystemFixture[1]], page: last });
  await expect(new InMemorySkillSources([source]).listPage(request)).resolves.toEqual({ items: [source], page: last });
});
