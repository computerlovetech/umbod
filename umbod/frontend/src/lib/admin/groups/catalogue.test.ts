import { describe, expect, it, vi } from 'vitest';
import { InMemoryGroupCatalogue } from './in-memory';
import { GroupsRoute } from './http-route';
import type { GroupCatalogue } from './port';
import { createGroupSchema, groupCatalogueResponseSchema } from './domain/schemas';
import { RecordingTransport } from '../recording-transport.test-support';
import { AdminApi } from '../infrastructure/admin-api';
import { browserTransport, SchemaValidationError } from '../infrastructure/transport';
import { InMemoryPublicConfigurationProvider } from '../infrastructure/public-configuration';

const team = { group_id: 'team', instance_id: 'a'.repeat(32), label: 'team', description: '', revision: 1 };

function httpCatalogue(fetch: typeof globalThis.fetch): GroupCatalogue {
  return new GroupsRoute(browserTransport({ fetch, configuration: new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp' }) }));
}

describe('group catalogue port', () => {
  it('returns isolated snapshots', async (): Promise<void> => {
    const catalogue: GroupCatalogue = new InMemoryGroupCatalogue([team]);
    (await catalogue.list())[0].group_id = 'changed';
    expect(await catalogue.list()).toEqual([team]);
  });
});

describe('metadata contracts', () => {
  it('creates and revision-checks metadata while retaining the exact ID', async (): Promise<void> => {
    const catalogue = new InMemoryGroupCatalogue();
    const group = { group_id: ' /../exact ', label: ' Operators ', description: 'Reports' };
    await catalogue.create(group);
    await catalogue.create({ ...group, label: 'Different label', description: 'Different description' });
    const [created] = await catalogue.list();
    expect(created.instance_id).toMatch(/^[0-9a-f]{32}$/);
    expect(created).toMatchObject({ ...group, label: 'Operators', revision: 1 });
    await expect(catalogue.update({ ...group, expected_revision: 2 })).rejects.toMatchObject({ status: 409 });
    await expect(catalogue.update({ ...group, group_id: 'absent', expected_revision: 1 })).rejects.toMatchObject({ status: 404 });
    await expect(catalogue.update({ ...group, label: ' Readers ', expected_revision: 1 })).resolves.toEqual({ ...group, label: 'Readers', revision: 2 });
    expect(await catalogue.list()).toEqual([{ ...created, label: 'Readers', revision: 2 }]);
  });
  it.each(['.', '..', ' /../claim/ ', 'group?x=#%'])('uses body IDs for creation and updates for %j', async (group_id): Promise<void> => {
    const group = { group_id, label: 'Label', description: '', revision: 2 };
    const fetch = vi.fn<typeof globalThis.fetch>((_url, init): Promise<Response> => Promise.resolve(init?.method === 'PUT' ? Response.json(group) : new Response(null, { status: 204 })));
    const catalogue = httpCatalogue(fetch);
    await catalogue.create({ group_id, label: ' Label ', description: '' });
    expect(fetch).toHaveBeenLastCalledWith('/api/admin/groups', expect.objectContaining({ method: 'POST', body: JSON.stringify({ label: 'Label', description: '', group_id }) }));
    expect(await catalogue.update({ group_id, label: ' Label ', description: '', expected_revision: 1 })).toEqual(group);
    expect(fetch).toHaveBeenLastCalledWith('/api/admin/groups', expect.objectContaining({ method: 'PUT', body: JSON.stringify({ label: 'Label', description: '', group_id, expected_revision: 1 }) }));
  });
  it.each([
    { label: '', description: '' },
    { label: ' ', description: '' },
    { label: 'x'.repeat(201), description: '' },
    { label: 'Valid', description: 'x'.repeat(2001) }
  ])('rejects invalid explicit metadata before dispatch', async (metadata): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    await expect(httpCatalogue(fetch).create({ group_id: 'exact', ...metadata })).rejects.toBeInstanceOf(SchemaValidationError);
    expect(fetch).not.toHaveBeenCalled();
  });
  it.each(['', ' ', '\n'])('updates preserved blank legacy ID %j without permitting its creation', async (group_id): Promise<void> => {
    const catalogue = new InMemoryGroupCatalogue([{ ...team, group_id, label: group_id }]);
    await expect(catalogue.create({ group_id, label: 'Repaired label', description: '' })).rejects.toThrow();
    await expect(catalogue.update({ group_id, label: 'Repaired label', description: '', expected_revision: 1 })).resolves.toEqual({ group_id, label: 'Repaired label', description: '', revision: 2 });
  });
  it('accepts legacy labels verbatim and rejects nonpositive revisions', async (): Promise<void> => {
    const label = ' legacy '.repeat(100);
    const group = { group_id: label, label, description: '', revision: 1 };
    const catalogue = httpCatalogue((): Promise<Response> => Promise.resolve(new Response(JSON.stringify({ groups: [{ ...team, ...group }] }))));
    expect(await catalogue.list()).toEqual([{ ...team, ...group }]);
    const invalid = httpCatalogue((): Promise<Response> => Promise.resolve(new Response(JSON.stringify({ ...group, revision: 0 }))));
    await expect(invalid.update({ group_id: label, label: 'New', description: '', expected_revision: 1 })).rejects.toBeInstanceOf(SchemaValidationError);
  });
});

describe('shared registry HTTP boundary', () => {
  it('lists and creates groups with exact IDs through the shared catalogue', async (): Promise<void> => {
    const group = { instance_id: 'a'.repeat(32), group_id: ' exact / group ', label: 'exact / group', description: '', revision: 1 };
    const transport = new RecordingTransport([{ groups: [group] }]);
    const api = new AdminApi(transport);
    expect(await api.groups.list()).toEqual([group]);
    const creation = { group_id: group.group_id, label: group.label, description: group.description };
    await api.groups.create(creation);
    const calls = transport.requests;
    expect(calls).toHaveLength(2);
    expect(calls[0]).toMatchObject({ method: 'GET', path: '/admin/groups', outputSchema: groupCatalogueResponseSchema });
    expect(calls[1]).toMatchObject({ method: 'POST', path: '/admin/groups', body: creation, inputSchema: createGroupSchema });
  });
  it('rejects a blank group ID before HTTP dispatch', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>();
    await expect(httpCatalogue(fetch).create({ group_id: ' ', label: 'Group', description: '' })).rejects.toBeInstanceOf(SchemaValidationError);
    expect(fetch).not.toHaveBeenCalled();
  });
  it('preserves observed legacy IDs', async (): Promise<void> => {
    const groups = [{ ...team, group_id: '' }, { ...team, group_id: ' ', instance_id: 'b'.repeat(32) }];
    const catalogue = httpCatalogue((): Promise<Response> => Promise.resolve(new Response(JSON.stringify({ groups }))));
    expect(await catalogue.list()).toEqual(groups);
    expect(await new InMemoryGroupCatalogue(groups).list()).toEqual(groups);
  });
  it.each([
    [team, { ...team, group_id: 'other' }],
    [team, { ...team, instance_id: 'b'.repeat(32) }],
    [{ ...team, instance_id: undefined }],
    [{ ...team, instance_id: 'invalid' }],
    [{ ...team, group_id: 123 }],
    [{ ...team, extra: true }]
  ].map((groups) => ({ groups })))('rejects malformed or duplicate catalogue rows %#', async ({ groups }): Promise<void> => {
    const catalogue = httpCatalogue((): Promise<Response> => Promise.resolve(Response.json({ groups })));
    await expect(catalogue.list()).rejects.toMatchObject({ direction: 'inbound' });
    const paged = httpCatalogue((): Promise<Response> => Promise.resolve(Response.json({ items: groups, page: { has_more: false, next_cursor: null } })));
    await expect(paged.listPage({ page_size: 2 })).rejects.toMatchObject({ direction: 'inbound' });
  });
  it('rejects a catalogue row as a metadata update response', async (): Promise<void> => {
    const catalogue = httpCatalogue((): Promise<Response> => Promise.resolve(Response.json({ ...team, revision: 2 })));
    await expect(catalogue.update({ group_id: team.group_id, label: team.label, description: '', expected_revision: 1 }))
      .rejects.toMatchObject({ direction: 'inbound' });
  });
});
