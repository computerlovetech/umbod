import { describe, expect, test } from 'vitest';
import { load as diagnostics } from './+page';
import { load as configuration } from '../insights/agent-behaviour/configuration/+page';

describe('Agent diagnostics navigation', (): void => {
  test.each(['', '?tab=patterns', '?tab=unknown&filter=a'])('serves standalone patterns at /admin/agent-diagnostics%s', (query): void => {
    const url = new URL(`https://umbod.test/admin/agent-diagnostics${query}#patterns`);
    expect(diagnostics({ url } as never)).toBeUndefined();
  });

  test.each([
    { load: diagnostics, source: '/admin/agent-diagnostics?tab=reporting', target: '/admin/system-settings?section=agent-diagnostics' },
    { load: diagnostics, source: '/admin/agent-diagnostics?section=filesystem&tab=reporting&filter=a&filter=b', target: '/admin/system-settings?section=agent-diagnostics&filter=a&filter=b' },
    { load: configuration, source: '/admin/insights/agent-behaviour/configuration', target: '/admin/agent-diagnostics' },
    { load: configuration, source: '/admin/insights/agent-behaviour/configuration?tab=patterns&filter=a&filter=b', target: '/admin/agent-diagnostics?filter=a&filter=b' },
    { load: configuration, source: '/admin/insights/agent-behaviour/configuration?tab=reporting&section=filesystem&filter=a&filter=b', target: '/admin/system-settings?section=agent-diagnostics&filter=a&filter=b' }
  ])('redirects $source to $target while preserving the fragment', async ({ load, source, target }): Promise<void> => {
    const url = new URL(`https://umbod.test${source}#results`);
    Object.defineProperty(url, 'hash', { get(): never { throw new Error('The router does not expose url.hash in load'); } });
    await expect(async () => load({ url } as never)).rejects.toMatchObject({ status: 307, location: `${target}#results` });
  });
});
