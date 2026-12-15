import { expect, test, vi } from 'vitest';
import { AdminApi } from './infrastructure/admin-api';
import type { TransportRequest } from './infrastructure/transport';

test.each(['native', 'downstream_mcp', 'portable'] as const)('posts bodyless %s publication commands with the raw identifier encoded once', async (kind): Promise<void> => {
  const calls: TransportRequest<unknown>[] = [];
  const { publication } = new AdminApi({
    request<T>(request: TransportRequest<T>): Promise<T> {
      calls.push(request);
      if (!request.outputSchema) throw new Error('Missing publication receipt schema');
      const receipt = { connector_id: 'a b/c', publication_status: request.path.endsWith('/publish') ? 'published' : 'unpublished' };
      expect(request.outputSchema.safeParse({ ...receipt, connector_id: 'other' }).success).toBe(false);
      expect(request.outputSchema.safeParse({ ...receipt, publication_status: 'draft' }).success).toBe(false);
      return Promise.resolve(request.outputSchema.parse(receipt));
    }
  });
  const { signal } = new AbortController();
  for (const action of ['publish', 'unpublish'] as const) {
    await expect(publication.change(kind, 'a b/c', action, signal)).resolves.toEqual({
      connector_id: 'a b/c', publication_status: action === 'publish' ? 'published' : 'unpublished'
    });
  }
  expect(calls.map(({ method, path, signal, body, requestBody }) => ({ method, path, signal, body, requestBody }))).toStrictEqual(['publish', 'unpublish'].map((action) => ({
    method: 'POST', path: `/admin/connectors/${kind}/a%20b%2Fc/${action}`, signal, body: undefined, requestBody: undefined
  })));
});

test.each(['', '.', '..', ' a '])('rejects invalid publication identifier %j before transport', async (id): Promise<void> => {
  const request = vi.fn();
  await expect(new AdminApi({ request }).publication.change('native', id, 'publish')).rejects.toMatchObject({ direction: 'outbound' });
  expect(request).not.toHaveBeenCalled();
});
