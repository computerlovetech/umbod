import { describe, expect, it, vi } from 'vitest';
import { BrowserRequestError } from '#lib/admin/infrastructure/browser-request.js';
import { MountedDetailProxy } from './mounted-detail-proxy.svelte';

type Deferred<T> = { promise: Promise<T>; resolve: (value: T) => void; reject: (error: Error) => void };
function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((accept, decline) => { resolve = accept; reject = decline; });
  return { promise, resolve, reject };
}
async function flush(): Promise<void> { await Promise.resolve(); await Promise.resolve(); }

describe('MountedDetailProxy', (): void => {
  it('seeds SSR detail and reuses its cache without loading', (): void => {
    const loader = vi.fn(async (): Promise<string> => 'loaded');
    const proxy = new MountedDetailProxy({ selectedId: 'a', initialDetail: 'seed', loadDetail: loader });
    proxy.select('a');
    expect(proxy.mounted).toBe('seed');
    expect(loader).not.toHaveBeenCalled();
  });

  it.each(['constructor', '__proto__', 'toString'])('caches prototype-like ID %s safely', (id): void => {
    const proxy = new MountedDetailProxy({ selectedId: id, initialDetail: `${id}-detail` });
    expect(proxy.read(id)).toBe(`${id}-detail`);
    proxy.select(id);
    expect(proxy.mounted).toBe(`${id}-detail`);
  });

  it('retries a failed selected detail', async (): Promise<void> => {
    const loader = vi.fn().mockRejectedValueOnce(new BrowserRequestError(undefined, new Error('failed'))).mockResolvedValueOnce('ready');
    const proxy = new MountedDetailProxy<string>({ selectedId: 'a', loadDetail: loader });
    proxy.retry(); await flush();
    expect(proxy.failed).toBe(true);
    proxy.retry(); await flush();
    expect(proxy.mounted).toBe('ready');
  });

  it('caches stale cross-selection success even when abort is ignored', async (): Promise<void> => {
    const a = deferred<string>();
    const loader = vi.fn((id: string): Promise<string> => id === 'a' ? a.promise : Promise.resolve('b'));
    const proxy = new MountedDetailProxy<string>({ loadDetail: loader });
    proxy.select('a');
    proxy.select('b');
    await flush();
    a.resolve('a');
    await flush();
    expect(proxy.selectedId).toBe('b');
    expect(proxy.mounted).toBe('b');
    expect(proxy.failed).toBe(false);
    proxy.select('a');
    expect(proxy.mounted).toBe('a');
    expect(loader).toHaveBeenCalledTimes(2);
  });

  it('reloads A after switching to cached B and ignores the earlier A result', async (): Promise<void> => {
    const first = deferred<string>();
    const second = deferred<string>();
    const loader = vi.fn<(id: string, signal?: AbortSignal) => Promise<string>>()
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const proxy = new MountedDetailProxy({ selectedId: 'b', initialDetail: 'cached', loadDetail: loader });

    proxy.select('a');
    proxy.select('b');
    expect(proxy.mounted).toBe('cached');
    expect(loader.mock.calls[0]?.[1]?.aborted).toBe(true);
    proxy.select('a');
    expect(loader).toHaveBeenCalledTimes(2);
    expect(proxy.loading).toBe(true);

    second.resolve('fresh');
    await flush();
    expect(proxy.mounted).toBe('fresh');
    expect(proxy.loading).toBe(false);
    first.resolve('obsolete');
    await flush();
    expect(proxy.mounted).toBe('fresh');
    expect(proxy.read('a')).toBe('fresh');
  });

  it('keeps the current selection pending when an obsolete request fails', async (): Promise<void> => {
    const a = deferred<string>();
    const b = deferred<string>();
    const proxy = new MountedDetailProxy<string>({
      loadDetail: (id: string): Promise<string> => id === 'a' ? a.promise : b.promise
    });

    const obsolete = proxy.fetch('a');
    const current = proxy.fetch('b');
    a.reject(new BrowserRequestError(undefined, new Error('failed')));
    await obsolete;
    expect(proxy.selectedId).toBe('b');
    expect(proxy.loading).toBe(true);
    expect(proxy.failed).toBe(false);

    b.resolve('ready');
    await current;
    expect(proxy.mounted).toBe('ready');
    expect(proxy.loading).toBe(false);
    expect(proxy.failed).toBe(false);
  });

  it('prevents an older same-ID request from overwriting a retry', async (): Promise<void> => {
    const first = deferred<string>(); const second = deferred<string>();
    const loader = vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const proxy = new MountedDetailProxy<string>({ selectedId: 'a', loadDetail: loader });
    proxy.retry(); proxy.retry(); second.resolve('new'); await flush(); first.resolve('old'); await flush();
    expect(proxy.mounted).toBe('new');
    expect(proxy.read('a')).toBe('new');
  });
});
