import { describe, expect, test, vi } from 'vitest';
import { parseJsonText } from '#lib/admin/infrastructure/fetch.test-support.js';
import { OpenApiConnectorSetupState } from './openapi-connector-setup-state.svelte';

vi.mock('#lib/admin/infrastructure/public-configuration.js', () => ({
  publicConfigurationProvider: { get: async () => ({ apiBaseUrl: '/api', mcpBaseUrl: 'http://localhost:8011' }) }
}));

function response(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200 });
}

describe('OpenApiConnectorSetupState', () => {
  test('opens create mode with None authentication', () => {
    const state = new OpenApiConnectorSetupState();

    state.showCreate({ focus: vi.fn() } as unknown as HTMLElement);

    expect(state.open).toBe(true);
    expect(state.mode).toBe('create');
    expect(state.authenticationType).toBe('none');
    expect(state.configuredBearer).toBe(false);
  });

  test('opens configure mode with a validated masked Bearer configuration', async () => {
    const request = vi.fn(async () => response({
      configured: true,
      authentication_type: 'bearer',
      masked_token: '********'
    })) as unknown as typeof globalThis.fetch;
    const state = new OpenApiConnectorSetupState(request);

    await state.showConfigure({ focus: vi.fn() } as unknown as HTMLElement, 'billing', 'Billing', 'Billing', 'Manage billing resources');

    expect(state.mode).toBe('configure');
    expect(state.authenticationType).toBe('bearer');
    expect(state.configuredBearer).toBe(true);
    expect(JSON.stringify(state)).not.toContain('private-token');
  });

  test('reviews a URL document before saving the same document without a second fetch', async () => {
    const request = vi.fn<typeof fetch>(async () => response({ openapi: '3.1.0', info: { title: 'Billing API', description: 'Manage billing' }, servers: [{ url: 'https://api.example.net/v1' }], paths: {} }));
    const state = new OpenApiConnectorSetupState(request);
    state.showCreate({ focus: vi.fn() } as unknown as HTMLElement);
    state.setImportMode('url');
    state.replaceSpecificationUrl('https://example.com/openapi.json');
    await state.reviewSource(new FormData());
    expect(state.step).toBe(2);
    expect(state.servers).toEqual(['https://api.example.net/v1']);
    expect(state.approvedHostname).toBe('api.example.net');
    expect(state.displayName).toBe('Billing API');
    expect(state.capabilityDescription).toBe('Manage billing');
    await expect(state.prepareSubmission(new FormData())).resolves.toBe(false);
    state.confirmHostname();
    expect(state.step).toBe(3);
    const formData = new FormData();
    await expect(state.prepareSubmission(formData)).resolves.toBe(true);
    expect(formData.get('approvedHostname')).toBe('api.example.net');
    expect(request).toHaveBeenCalledTimes(1);
    expect(formData.get('importMode')).toBe('url');
    expect(parseJsonText(formData.get('document'))).toMatchObject({ openapi: '3.1.0' });
    expect(request).toHaveBeenCalledWith('https://example.com/openapi.json', {
      method: 'GET',
      credentials: 'omit',
      redirect: 'follow'
    });
  });

  test('rejects non-HTTPS specification URLs before fetching', async () => {
    const request = vi.fn() as unknown as typeof globalThis.fetch;
    const state = new OpenApiConnectorSetupState(request);
    state.showCreate({ focus: vi.fn() } as unknown as HTMLElement);
    state.setImportMode('url');
    state.replaceSpecificationUrl('http://example.com/openapi.json');

    await state.reviewSource(new FormData());
    expect(state.step).toBe(1);
    expect(state.urlError).toContain('HTTPS URL');
    expect(request).not.toHaveBeenCalled();
  });

  test('requires an explicit hostname when a reviewed file declares multiple hosts', async () => {
    const state = new OpenApiConnectorSetupState();
    state.showCreate({ focus: vi.fn() } as unknown as HTMLElement);
    const formData = new FormData();
    formData.set('file', new File([JSON.stringify({ openapi: '3.0.3', info: {}, paths: {}, servers: [{ url: 'https://first.example.net' }, { url: 'https://second.example.net' }] })], 'spec.json', { type: 'application/json' }));
    await state.reviewSource(formData);
    expect(state.step).toBe(2);
    expect(state.servers).toHaveLength(2);
    state.confirmHostname();
    expect(state.step).toBe(2);
  });

  test('submits the reviewed file without requiring its input on the final step', async () => {
    const state = new OpenApiConnectorSetupState();
    state.showCreate({ focus: vi.fn() } as unknown as HTMLElement);
    const source = new FormData();
    const file = new File([JSON.stringify({ openapi: '3.0.3', info: {}, paths: {}, servers: [{ url: 'https://api.example.net' }] })], 'spec.json', { type: 'application/json' });
    source.set('file', file);
    await state.reviewSource(source);
    state.confirmHostname();
    const submission = new FormData();
    await expect(state.prepareSubmission(submission)).resolves.toBe(true);
    expect(submission.get('file')).toBe(file);
    expect(submission.get('approvedHostname')).toBe('api.example.net');
  });

  test('ignores a specification response after the wizard is closed', async () => {
    const pending = Promise.withResolvers<Response>();
    const state = new OpenApiConnectorSetupState(() => pending.promise);
    const trigger = { focus: vi.fn() } as unknown as HTMLElement;
    state.showCreate(trigger);
    state.setImportMode('url');
    state.replaceSpecificationUrl('https://example.com/openapi.json');
    const review = state.reviewSource(new FormData());
    expect(state.submitting).toBe(true);
    state.close();
    state.showCreate(trigger);
    pending.resolve(response({ openapi: '3.1.0', info: { title: 'Old source' } }));
    await review;
    expect(state.step).toBe(1);
    expect(state.displayName).toBe('');
    expect(state.submitting).toBe(false);
  });

  test.each(['create', 'configure'] as const)('closes %s setup on successful SPA redirect', async (mode) => {
    const state = new OpenApiConnectorSetupState(vi.fn(async () => response({ configured: false, authentication_type: 'none', masked_token: null })));
    const trigger = { focus: vi.fn() } as unknown as HTMLElement;
    if (mode === 'create') state.showCreate(trigger); else await state.showConfigure(trigger, 'billing', 'Billing', 'billing', 'Manage billing');
    state.beginSubmit();
    state.completeSubmit({ type: 'redirect', location: '/admin/openapi-connectors?connector=billing' });
    expect(state.open).toBe(false);
    expect(state.submitting).toBe(false);
  });

  test('blocks duplicate setup after actionable cleanup warning', () => {
    const state = new OpenApiConnectorSetupState();
    state.showCreate({ focus: vi.fn() } as unknown as HTMLElement);
    state.completeSubmit({ type: 'success', data: { status: 'warning', message: 'Remove connector billing before retrying.' } });
    expect(state.setupBlocked).toBe(true);
    expect(state.message).toContain('billing');
  });

  test('exposes malformed configure responses as implementation errors', async () => {
    const request = vi.fn(async () => response({
      configured: true,
      authentication_type: 'bearer',
      masked_token: 'private-token'
    })) as unknown as typeof globalThis.fetch;
    const state = new OpenApiConnectorSetupState(request);

    await expect(state.showConfigure({ focus: vi.fn() } as unknown as HTMLElement, 'billing', 'Billing', 'Billing', 'Manage billing resources')).rejects.toThrow();
    expect(state.open).toBe(false);
  });
});
