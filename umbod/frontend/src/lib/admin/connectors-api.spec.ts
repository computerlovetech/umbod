import { InMemoryPublicConfigurationProvider } from './infrastructure/public-configuration';
import { describe, expect, test, vi } from 'vitest';
import { browserTransport, type Transport, type TransportRequest } from './infrastructure/transport';
import { AdminApi } from './infrastructure/admin-api';
import { connectorApiItemSchema, mapConnectorConfigurationApiResponse, type ConnectorConfigurationApiResponse } from './connectors';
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

function savedForm(id: string): ConnectorConfigurationApiResponse {
  return {
    resource: { kind: 'native', id }, configured: true, display_name: 'Example', description: 'Native connector',
    values: {}, configured_secrets: ['token'], available_actions: ['validate', 'save'], revision: 'a'.repeat(64),
    schema: {
      type: 'object', additionalProperties: false, required: ['token'],
      properties: { token: { type: 'string', title: 'Token', writeOnly: true, minLength: 1 } }
    }
  };
}

describe('native configuration route contracts', () => {
  test('accepts additive metadata but rejects unsafe or unsupported forms', async (): Promise<void> => {
    const form = savedForm('c1');
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValueOnce(jsonResponse({
      ...form, future: true, available_actions: [...form.available_actions, 'future']
    }));
    const route = apiFromFetch(fetch);
    await expect(route.get('c1')).resolves.toEqual(form);
    for (const change of [
      { values: { token: '**********' } }, { values: { unknown: 'discarded' } }, { configured_secrets: ['unknown'] },
      { available_actions: ['validate'] }, { revision: 1 }, { schema: { ...form.schema, additionalProperties: true } },
      { schema: { ...form.schema, properties: { token: { ...form.schema.properties.token, type: 'array' } } } },
      { schema: { ...form.schema, properties: { token: { ...form.schema.properties.token, default: 'bad' } } } }
    ]) {
      fetch.mockResolvedValueOnce(jsonResponse({ ...form, ...change }));
      await expect(route.get('c1')).rejects.toMatchObject({ direction: 'inbound' });
    }
  });

  test('maps primitive fields, patterns and public defaults without filling in credentials', async (): Promise<void> => {
    const saved = savedForm('c1');
    const form = {
      ...saved, values: { label: 'team', enabled: false, ratio: 0.3 },
      schema: { ...saved.schema, properties: {
        ...saved.schema.properties,
        label: { title: 'Label', type: 'string', writeOnly: false, pattern: '^[a-z]+$' },
        enabled: { title: 'Enabled', type: 'boolean', writeOnly: false, default: true },
        ratio: { title: 'Ratio', type: 'number', writeOnly: false, exclusiveMinimum: 0 },
        count: { title: 'Count', type: 'integer', writeOnly: false, minimum: 0, default: 0 }
      } }
    };
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValueOnce(jsonResponse(form));
    const route = apiFromFetch(fetch);
    const ready = mapConnectorConfigurationApiResponse(await route.get('c1'));
    expect(ready.fields.map((field) => field.value)).toEqual(['', 'team', 'false', '0.3', '0']);
    for (const change of [{ enabled: 'false' }, { ratio: 0 }, { count: 1.1 }]) {
      fetch.mockResolvedValueOnce(jsonResponse({ ...form, values: { ...form.values, ...change } }));
      await expect(route.get('c1')).rejects.toMatchObject({ direction: 'inbound' });
    }
  });

  test('validates and saves the candidate with the same encoded identifier', async (): Promise<void> => {
    const calls: TransportRequest<unknown>[] = [];
    const transport: Transport = {
      request<T>(request: TransportRequest<T>): Promise<T> {
        calls.push(request);
        if (request.requestBody?.kind !== 'json') throw new Error('Expected JSON');
        const { schema, value } = request.requestBody;
        expect(schema.parse(value)).toEqual({ configuration: { token: 'x' } });
        expect(schema.safeParse({ configuration: { token: {} } }).success).toBe(false);
        if (!request.outputSchema) throw new Error('Expected a response schema');
        return request.outputSchema.parseAsync(request.method === 'POST'
          ? { valid: true }
          : savedForm('c/1'));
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

  test('does not echo diagnostic detail fields or messages', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(
      jsonResponse({ detail: [{ loc: ['body', 'private-name'], msg: 'private-detail' }] }, { status: 422, statusText: 'Unprocessable Entity' })
    );
    const result = await checkConnectorConfiguration(apiFromFetch(fetch), 'c1', { token: '' });

    expect(result).toEqual({ status: 'failed', reloadRequired: false, errorMessage: 'Check the settings and credentials, then try again.' });
  });
});

describe('saveConnectorConfiguration', () => {
  test('does not confirm a save for another connector', async (): Promise<void> => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(jsonResponse(savedForm('another')));
    await expect(saveConnectorConfiguration(apiFromFetch(fetch), 'c1', {})).resolves.toMatchObject({ status: 'failed' });
  });

  test('returns saved on success', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(jsonResponse(savedForm('c1')));
    const result = await saveConnectorConfiguration(apiFromFetch(fetch), 'c1', { token: 'x' });

    expect(result).toEqual({ status: 'saved' });
  });

  test('allows correction without exposing raw validation details', async () => {
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(
      jsonResponse({ detail: [{ loc: ['body', 'private-name'], msg: 'private-detail' }] }, { status: 400, statusText: 'Bad Request' })
    );
    const result = await saveConnectorConfiguration(apiFromFetch(fetch), 'c1', { token: '' });

    expect(result).toEqual({ status: 'failed', reloadRequired: false, errorMessage: 'Check the settings and credentials, then try again.' });
  });
});
