import { describe, expect, test, vi } from 'vitest';
import { InMemoryNamespaceAdministration } from '../../../../tests/support/filesystem/in-memory-namespace-administration';
import { browserTransport } from '../infrastructure/transport';
import { RecordingTransport } from '../recording-transport.test-support';
import { NamespacesRoute } from './namespaces-route';
import { createNamespaceSchema, updateNamespaceSchema, sharedNamespaceSchema, type SharedNamespace } from './domain/namespaces';

const entry: SharedNamespace = {
  id: '00000000-0000-4000-8000-000000000001', root_node_id: '00000000-0000-4000-8000-000000000002',
  name: 'Research', description: 'Shared research', root_revision: 3, revision: 1,
  groups: [{ group_id: 'A / B+C', access: 'read' }, { group_id: 'writers', access: 'read_write' }]
};

describe('namespace HTTP contract', () => {
  test('sends metadata alone while retaining all returned assignments and root revisions', async (): Promise<void> => {
    const created = { ...entry, groups: [] };
    const renamed = { ...entry, name: 'Reports', revision: 2 };
    const cleared = { ...renamed, description: '', root_revision: 4, revision: 3 };
    const transport = new RecordingTransport([created, { namespaces: [entry] }, renamed, cleared]);
    const api = new NamespacesRoute(transport);
    const create = { name: entry.name, description: entry.description };
    const rename = { name: renamed.name, expected_revision: entry.revision };
    const clear = { name: renamed.name, expected_revision: renamed.revision, description: '', expected_root_revision: renamed.root_revision };
    await expect(api.create(create)).resolves.toEqual(created);
    await expect(api.list()).resolves.toEqual([entry]);
    await expect(api.update(entry.id, rename)).resolves.toEqual(renamed);
    await expect(api.update(entry.id, clear)).resolves.toEqual(cleared);
    const path = '/admin/filesystem/namespaces';
    expect(transport.requests.map(({ method, path, requestBody }) => [
      method, path, requestBody?.kind === 'json' ? requestBody.value : undefined
    ])).toEqual([
      ['POST', path, create], ['GET', path, undefined], ['PUT', `${path}/${entry.id}`, rename], ['PUT', `${path}/${entry.id}`, clear]
    ]);
  });

  test.each([{ groups: [] }, { groups: entry.groups }, { owner: 'caller' }, { name: '' }])(
    'blocks invalid or authority-bearing metadata before sending either write %#', async (change: object): Promise<void> => {
      const fetch = vi.fn<typeof globalThis.fetch>();
      const api = new NamespacesRoute(browserTransport({ fetch }));
      const input = { name: entry.name, ...change };
      await expect(api.create(input)).rejects.toMatchObject({ direction: 'outbound' });
      await expect(api.update(entry.id, { ...input, expected_revision: entry.revision })).rejects.toMatchObject({ direction: 'outbound' });
      expect(fetch).not.toHaveBeenCalled();
    }
  );

  test.each([
    { expected_root_revision: 1 }, { description: '' }, { description: 'Changed' },
    { description: null, expected_root_revision: 1 }, { description: 'Changed', expected_root_revision: null },
    { description: 'Changed', expected_root_revision: 0 }
  ])('requires paired description and root revision %#', (change: object): void => {
    expect(updateNamespaceSchema.safeParse({ name: entry.name, expected_revision: 1, ...change }).success).toBe(false);
  });

  test('rejects explicit null creation descriptions', (): void => {
    expect(createNamespaceSchema.safeParse({ name: entry.name, description: null }).success).toBe(false);
  });

  test.each([
    { description: undefined }, { root_revision: undefined }, { groups: undefined },
    { groups: [...entry.groups, entry.groups[0]] }, { groups: [{ group_id: 'readers', access: 'share' }] }
  ])('requires complete and consistent namespace responses %#', (change: object): void => {
    expect(sharedNamespaceSchema.safeParse({ ...entry, ...change }).success).toBe(false);
  });
});

describe('in-memory namespace metadata', () => {
  test('creates without grants and retains seeded access when renaming and clearing a description', async (): Promise<void> => {
    const api = new InMemoryNamespaceAdministration([]);
    await expect(api.create({ name: 'New' })).resolves.toMatchObject({ groups: [], description: '' });
    const seeded = api.seed({ name: entry.name, groups: entry.groups, description: entry.description });
    const renamed = await api.update(seeded.id, { name: 'Reports', expected_revision: seeded.revision });
    expect(renamed).toEqual({ ...seeded, name: 'Reports', revision: 2 });
    await expect(api.update(seeded.id, {
      name: renamed.name, expected_revision: renamed.revision, description: '', expected_root_revision: renamed.root_revision
    })).resolves.toEqual({ ...renamed, description: '', revision: 3, root_revision: 2 });
  });

  test.each([{ expected_revision: 2 }, { expected_root_revision: 2 }])('rejects stale metadata without changes %#', async (change: object): Promise<void> => {
    const api = new InMemoryNamespaceAdministration([entry]);
    await expect(api.update(entry.id, {
      name: 'Reports', description: '', expected_revision: entry.revision, expected_root_revision: entry.root_revision, ...change
    })).rejects.toMatchObject({ status: 409 });
    await expect(api.list()).resolves.toEqual([entry]);
  });
});
