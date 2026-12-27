import { z } from 'zod';
import type { ConnectorKind } from './capability-descriptions';
import type { ConnectorConfiguration } from './connector-configuration';
import { connectorTargetSchema } from './connector-target';
import { configurationFor, connectionTestInput, configurationInputSchema } from './configuration-contract';
import { connectorConfigurationCheckResultSchema } from './connectors';
import { downstreamMcpConfigurationChangesSchema, downstreamMcpConnectorConfigurationSchema } from './downstream-mcp-connectors';
import { SchemaValidationError, type Transport } from './infrastructure/transport';
import { connectionTestResult, sdkConfigurationFor } from './sdk-connectors/domain/schemas';

const sdkTarget = connectorTargetSchema.extend({ kind: z.literal('sdk'), id: z.uuid() });

function configurationPath(kind: ConnectorKind, id: string, operation: 'configuration' | 'connection-test'): string {
  const request = (kind === 'sdk' ? sdkTarget : connectorTargetSchema).safeParse({ kind, id });
  if (!request.success) throw new SchemaValidationError('outbound', request.error.issues);
  return `/admin/connectors/${kind}/${encodeURIComponent(id)}/${operation}`;
}

export class ConnectorConfigurationRoute implements ConnectorConfiguration {
  readonly sdk: ConnectorConfiguration['sdk'];
  readonly downstream_mcp: ConnectorConfiguration['downstream_mcp'];

  constructor(transport: Transport, shared: { requireShared(id: string): Promise<void> }) {
    this.sdk = {
      get: async (id, signal) => transport.request({
        method: 'GET', path: configurationPath('sdk', id, 'configuration'), signal,
        outputSchema: sdkConfigurationFor(id)
      }),
      validate: async (id, value, signal) => transport.request({
        method: 'POST', path: `${configurationPath('sdk', id, 'configuration')}/validations`, signal,
        requestBody: { kind: 'json', value, schema: configurationInputSchema }, outputSchema: connectorConfigurationCheckResultSchema
      }),
      testConnection: async (id, revision, signal) => transport.request<z.infer<typeof connectionTestResult>>({
        method: 'POST', path: configurationPath('sdk', id, 'connection-test'), signal,
        privateSameOrigin: true, expectedStatus: 200,
        requestBody: { kind: 'json', value: { expected_revision: revision }, schema: connectionTestInput },
        outputSchema: connectionTestResult
      })
    };
    this.downstream_mcp = {
      async replace(id, value, signal) {
        const path = configurationPath('downstream_mcp', id, 'configuration');
        await shared.requireShared(id);
        return transport.request<z.infer<typeof downstreamMcpConnectorConfigurationSchema>>({
          method: 'PUT', path, signal,
          requestBody: {
            kind: 'json', value,
            schema: downstreamMcpConfigurationChangesSchema.transform(({ configuration, ...changes }) => ({
              ...changes,
              configuration: Object.fromEntries(Object.entries(configuration).filter(([, item]) => item != null))
            }))
          },
          outputSchema: configurationFor('downstream_mcp', id).transform((form): unknown => ({
            ...form.values, header_type: form.values.header_type ?? 'bearer',
            custom_header_name: form.values.custom_header_name ?? null,
            authorization_mode: 'shared', credential_configured: form.configured_secrets.includes('bearer_token')
          })).pipe(downstreamMcpConnectorConfigurationSchema)
        });
      }
    };
  }
}
