import { afterEach, describe, expect, it, vi } from 'vitest';
import { render } from 'svelte/server';
import { configuredWorkspaceSession } from '#lib/workspace/session-presentation.js';
import { Window } from 'happy-dom';
import { load } from './+page';
import GroupsPage from './+page.svelte';
import { publicConfigurationProvider } from '#lib/admin/infrastructure/public-configuration.js';
import { AuthenticationRequiredError, SchemaValidationError } from '#lib/admin/infrastructure/transport.js';

afterEach((): void => { vi.restoreAllMocks(); });

describe('groups route', () => {
  it('loads validated metadata without loading permission inventories', async (): Promise<void> => {
    vi.spyOn(publicConfigurationProvider, 'get').mockResolvedValue({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp', filesystemPreviewMaxBytes: 257, filesystemEnabled: true });
    const groups = [{ group_id: ' /../exact ', label: 'Operators', description: 'Report owners', revision: 2 }];
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(new Response(JSON.stringify({ groups })));
    await expect(load({ fetch, parent: vi.fn() } as never)).resolves.toEqual({ groups });
    expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/admin/groups', expect.objectContaining({ method: 'GET' }));
  });
  it('rejects malformed catalogue responses', async (): Promise<void> => {
    vi.spyOn(publicConfigurationProvider, 'get').mockResolvedValue({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp', filesystemPreviewMaxBytes: 257, filesystemEnabled: true });
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(new Response(JSON.stringify({ groups: [{ group_id: 'exact', label: 'Label', description: '', revision: 0 }] })));
    await expect(load({ fetch, parent: vi.fn() } as never)).rejects.toBeInstanceOf(SchemaValidationError);
  });
  it.each([401, 403])('preserves authorization failure %s', async (status): Promise<void> => {
    vi.spyOn(publicConfigurationProvider, 'get').mockResolvedValue({ apiBaseUrl: '/api', mcpBaseUrl: '/mcp', filesystemPreviewMaxBytes: 257, filesystemEnabled: true });
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(new Response('{}', { status }));
    if (status === 401) await expect(load({ fetch, parent: vi.fn() } as never)).rejects.toBeInstanceOf(AuthenticationRequiredError);
    else await expect(load({ fetch, parent: vi.fn() } as never)).rejects.toMatchObject({ status: 403 });
  });
  it('defers catalogue requests until the administration guard succeeds', async (): Promise<void> => {
    const fetch = vi.fn();
    const denial = { status: 403 };
    const parent = vi.fn().mockRejectedValue(denial);
    await expect(load({ fetch, parent } as never)).rejects.toBe(denial);
    expect(fetch).not.toHaveBeenCalled();
  });

  it('renders the nested Groups heading and existing creation controls', (): void => {
    const body = render(GroupsPage, { props: { data: { groups: [], accountIdentity: { kind: 'hidden' }, sessionPresentation: configuredWorkspaceSession, filesystemEnabled: true } } }).body;
    const document = new Window().document;
    document.body.innerHTML = body;
    expect(document.querySelector('h2#groups-title')?.textContent).toBe('Groups');
    expect(document.querySelector('.subpage-container > header .page-actions button')?.textContent).toBe('Add Group');
    expect(document.querySelector('section[aria-labelledby="groups-title"]')).not.toBeNull();
  });
});
