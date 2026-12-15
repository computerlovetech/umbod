import { InMemoryPublicConfigurationProvider } from './infrastructure/public-configuration';
import { describe, expect, test, vi } from 'vitest';
import { browserTransport, type Transport, type TransportRequest } from './infrastructure/transport';
import { AdminApi } from './infrastructure/admin-api';
import { connectorApiItemSchema } from './connectors';
import {
  checkConnectorConfiguration,
  saveConnectorConfiguration
} from './connectors-api';

function apiFromFetch(fetch: typeof globalThis.fetch): AdminApi['configuration']['native'] {
  const configuration = new InMemoryPublicConfigurationProvider({ apiBaseUrl: '/api', mcpBaseUrl: 'http://localhost:8011' });
  return new AdminApi(browserTransport({ fetch, configuration })).configuration.native;
}

function jsonResponse(body: unknown, init: ResponseInit = {}): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'content-type': 'application/json' },
    ...init
  });
}

describe('connector list schema', () => {
  test('rejects detail fields in list summaries', () => {
    const summary = {
      id: 'test', display_name: 'Test', description: 'Test connector', extension: { source: 'built-in' },
      publication_status: 'draft', available_actions: ['publish']
    };
    const detail = {
      id: 'test', display_name: 'Test', description: 'Test connector', capability_description: 'Echo messages',
      base_capability_description: 'Echo messages', effective_capability_description: 'Echo messages safely',
      capability_description_override: { state: 'overridden', revision: 2 },
      extension: { source: 'built-in', package: null }, publication_status: 'draft', tools: [{
        operation_name: 'echo', label: 'Echo', description: 'Echo input',
        parameters: { type: 'object', properties: {}, required: [] }, output_schema_status: 'absent'
      }]
    };
    expect(connectorApiItemSchema.parse(summary)).toEqual(summary);
    expect(connectorApiItemSchema.safeParse(detail).success).toBe(false);
  });

  test('rejects malformed summaries without guaranteed publication fields', () => {
    const summary = { id: 'test', display_name: 'Test', description: 'Test connector', extension: { source: 'built-in' } };
    expect(connectorApiItemSchema.safeParse(summary).success).toBe(false);
  });
});

describe('native configuration route contracts', () => {
  test('validates and saves the candidate with the same encoded identifier', async (): Promise<void> => {
    const calls: TransportRequest<unknown>[] = [];
    const transport: Transport = {
      request<T>(request: TransportRequest<T>): Promise<T> {
        calls.push(request);
        if (request.requestBody?.kind !== 'json') throw new Error('Expected JSON');
        const { schema, value } = request.requestBody;
        expect(schema.parse(value)).toEqual({ configuration: { token: 'x' } });
        expect(schema.safeParse({ configuration: { token: 42 } }).success).toBe(false);
        if (!request.outputSchema) throw new Error('Expected a response schema');
        return request.outputSchema.parseAsync(request.method === 'POST'
          ? { valid: true }
          : { connector_id: 'c/1', status: 'configured', configuration: { token: '**********' } });
      }
    };
    const api = new AdminApi(transport).configuration.native;
    const candidate = { configuration: { token: 'x' } };
    await expect(api.validate('c/1', candidate)).resolves.toEqual({ valid: true });
    await expect(api.replace('c/1', candidate)).resolves.toBeUndefined();
    expect(calls.map(({ method, path }) => [method, path])).toEqual([
      ['POST', '/admin/connectors/native/c%2F1/configuration/validations'],
      ['PUT', '/admin/connectors/native/c%2F1/configuration']
    ]);
  });
});

describe('checkConnectorConfiguration', () => {
  test('returns valid when the connector check passes', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(jsonResponse({ valid: true, message: null, field_messages: {} }));
    const result = await checkConnectorConfiguration(apiFromFetch(fetch), 'c1', { token: 'x' });

    expect(result).toEqual({ status: 'valid' });
  });

  test('returns invalid with messages when the connector check fails', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(
      jsonResponse({ valid: false, message: 'Token rejected', field_messages: { token: 'Use a valid token' } })
    );
    const result = await checkConnectorConfiguration(apiFromFetch(fetch), 'c1', { token: 'bad' });

    expect(result).toEqual({ status: 'invalid', message: 'Token rejected', fieldMessages: { token: 'Use a valid token' } });
  });

  test('maps validation detail bodies into a failed result', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(
      jsonResponse({ detail: [{ loc: ['body', 'token'], msg: 'field required' }] }, { status: 422, statusText: 'Unprocessable Entity' })
    );
    const result = await checkConnectorConfiguration(apiFromFetch(fetch), 'c1', { token: '' });

    expect(result).toEqual({ status: 'failed', errorMessage: 'token: field required' });
  });
});

describe('saveConnectorConfiguration', () => {
  test('does not confirm a save for another connector', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(jsonResponse({ connector_id: 'another', status: 'configured', configuration: {} }));
    await expect(saveConnectorConfiguration(apiFromFetch(fetch), 'c1', {})).resolves.toMatchObject({ status: 'failed' });
  });

  test('returns saved on success', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(jsonResponse({ connector_id: 'c1', status: 'configured', configuration: { token: '**********' } }));
    const result = await saveConnectorConfiguration(apiFromFetch(fetch), 'c1', { token: 'x' });

    expect(result).toEqual({ status: 'saved' });
  });

  test('maps validation detail bodies into an error message', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(
      jsonResponse({ detail: [{ loc: ['body', 'token'], msg: 'field required' }] }, { status: 400, statusText: 'Bad Request' })
    );
    const result = await saveConnectorConfiguration(apiFromFetch(fetch), 'c1', { token: '' });

    expect(result).toEqual({ status: 'failed', errorMessage: 'token: field required' });
  });
});
