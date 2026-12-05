import { afterEach, describe, expect, test, vi } from 'vitest';
import { publicConfigurationProvider, publicConfigurationSchema } from '#lib/admin/infrastructure/public-configuration.js';
import { load as loadRoot } from './+layout';
import { load as loadFiles } from './(workspace)/files/+page';
import { load as loadNamespaces } from './admin/access/namespaces/+page';
import { load as loadFilesystemPermissions } from './admin/access/permissions/filesystem/+page';

afterEach((): void => { vi.restoreAllMocks(); });

const bases = { apiBaseUrl: '/api', mcpBaseUrl: '/mcp' };

function parent(filesystemEnabled: boolean): () => Promise<{ filesystemEnabled: boolean }> {
  return async () => ({ filesystemEnabled });
}

function event(path: string, filesystemEnabled: boolean): never {
  return { parent: parent(filesystemEnabled), url: new URL(path, 'https://umbod.test') } as never;
}

describe('filesystem availability from public configuration', () => {
  test.each([
    [{ ...bases, filesystemEnabled: false }, false],
    [{ ...bases, filesystemEnabled: true }, true],
    [bases, true]
  ])('the root layout exposes the deployment setting %j as %s', async (configuration, expected): Promise<void> => {
    vi.spyOn(publicConfigurationProvider, 'get').mockResolvedValue(publicConfigurationSchema.parse(configuration));
    expect((await loadRoot()).filesystemEnabled).toBe(expected);
  });
});

describe('routes when the filesystem is off', () => {
  test.each(['/files', '/files?node=0198c2a4-7b1e-7c3a-9a51-0d6c2f7f5e11', '/files?shared'])('%s is not found and sends no request', async (path): Promise<void> => {
    const request = vi.fn<typeof fetch>();
    vi.stubGlobal('fetch', request);
    try {
      await expect(loadFiles(event(path, false))).rejects.toMatchObject({ status: 404 });
      expect(request).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  test('shared namespace administration is not found', async (): Promise<void> => {
    await expect(loadNamespaces(event('/admin/access/namespaces', false))).rejects.toMatchObject({ status: 404 });
  });

  test.each([
    ['/admin/access/permissions/filesystem', '/admin/access/permissions/connectors'],
    ['/admin/access/permissions/filesystem?group=research%20%2F%20%2B%20team', '/admin/access/permissions/connectors?group=research%20%2F%20%2B%20team'],
    ['/admin/access/permissions/filesystem?group=team#top', '/admin/access/permissions/connectors?group=team#top']
  ])('%s lands on the connectors tab', async (path, location): Promise<void> => {
    await expect(loadFilesystemPermissions(event(path, false))).rejects.toMatchObject({ status: 307, location });
  });

  test('a rejected administration guard is preserved', async (): Promise<void> => {
    const denial = { status: 403 };
    const guarded = { parent: vi.fn().mockRejectedValue(denial), url: new URL('https://umbod.test/admin/access/namespaces') } as never;
    await expect(loadNamespaces(guarded)).rejects.toBe(denial);
    await expect(loadFilesystemPermissions(guarded)).rejects.toBe(denial);
  });
});

describe('routes when the filesystem is on', () => {
  test('filesystem routes load without interception', async (): Promise<void> => {
    await expect(loadFiles(event('/files?node=0198c2a4-7b1e-7c3a-9a51-0d6c2f7f5e11', true))).resolves.toBeUndefined();
    await expect(loadNamespaces(event('/admin/access/namespaces', true))).resolves.toBeUndefined();
    await expect(loadFilesystemPermissions(event('/admin/access/permissions/filesystem?group=team', true))).resolves.toBeUndefined();
  });
});
