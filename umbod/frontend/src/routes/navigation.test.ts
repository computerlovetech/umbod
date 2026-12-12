import { describe, expect, test } from 'vitest';
import { load } from './+page';
import { load as loadLegacyActivity } from './(workspace)/insights/activity/+page';
import { load as loadLegacyTelemetry } from './(workspace)/getting-started/telemetry/+page';
import { suppressesApplicationHeader } from '#lib/workspace/navigation.js';

describe('workspace entry', () => {
  test.each(['/admin', '/admin/(connector-workspace)/connectors', '/(workspace)/dashboard', '/(workspace)/settings/tokens', '/dashboard/preview', '/setup/[setupId]'])('uses only the route shell for %s', (routeId: string): void => {
    expect(suppressesApplicationHeader(routeId, '/example')).toBe(true);
  });

  test.each([null, '/', '/dashboard/preview-other', '/administrator', '/(workspace)-other'])('shows the application header for %s', (routeId: string | null): void => {
    expect(suppressesApplicationHeader(routeId, '/example')).toBe(false);
  });
  test.each(['/files/missing', '/admin/missing'])('preserves fallback chrome on unmatched workspace URL %s', (pathname: string): void => {
    expect(suppressesApplicationHeader(null, pathname)).toBe(true);
  });

  test.each(['', '?tab=tokens#setup'])('redirects legacy telemetry bookmarks to Tokens (%s)', (suffix: string): void => {
    const url = new URL(`https://umbod.test/getting-started/telemetry${suffix}`);
    expect(() => loadLegacyTelemetry({ url })).toThrow(expect.objectContaining({ status: 307, location: `/settings/tokens${suffix}` }));
  });

  test.each(['', '?days=30#recent'])('redirects legacy activity bookmarks to Dashboard (%s)', (suffix: string): void => {
    const url = new URL(`https://umbod.test/insights/activity${suffix}`);
    expect(() => loadLegacyActivity({ url })).toThrow(expect.objectContaining({ status: 307, location: `/dashboard${suffix}` }));
  });

  test('root redirects temporarily to the dashboard', async (): Promise<void> => {
    await expect(async () => load({} as never)).rejects.toMatchObject({ status: 307, location: '/dashboard' });
  });
});
