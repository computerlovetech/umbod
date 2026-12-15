import type { z } from 'zod';
import type { ConnectorKind } from './capability-descriptions';
import type { ConnectorConfiguration } from './connector-configuration';
import { connectorTargetSchema } from './connector-target';
import {
  connectorConfigurationApiResponseSchema, connectorConfigurationCheckResultSchema,
  saveConnectorConfigurationRequestSchema, savedConnectorConfigurationSchema, type ConnectorConfigurationCheckResult
} from './connectors';
import { downstreamMcpConnectorConfigurationInputSchema, downstreamMcpConnectorConfigurationSchema } from './downstream-mcp-connectors';
import { SchemaValidationError, type Transport } from './infrastructure/transport';
import { portableConfigurationInputSchema, portableConnectorConfigurationSchema } from './portable-connectors/domain/schemas';

function configurationPath(kind: ConnectorKind, id: string): string {
  const request = connectorTargetSchema.safeParse({ kind, id });
  if (!request.success) throw new SchemaValidationError('outbound', request.error.issues);
  return `/admin/connectors/${kind}/${encodeURIComponent(id)}/configuration`;
}

class CheckedConfigurationRoute<Input, Detail, Result> {
  constructor(
    private readonly transport: Transport,
    private readonly kind: 'native' | 'portable',
    private readonly input: z.ZodType<Input>,
    private readonly detail: (id: string) => z.ZodType<Detail>,
    private readonly result: (id: string) => z.ZodType<Result>
  ) {}

  async get(id: string, signal?: AbortSignal): Promise<Detail> {
    return this.transport.request({ method: 'GET', path: configurationPath(this.kind, id), signal, outputSchema: this.detail(id) });
  }

  async validate(id: string, value: Input, signal?: AbortSignal): Promise<ConnectorConfigurationCheckResult> {
    return this.transport.request({
      method: 'POST', path: `${configurationPath(this.kind, id)}/validations`, signal,
      requestBody: { kind: 'json', value, schema: this.input }, outputSchema: connectorConfigurationCheckResultSchema
    });
  }

  async replace(id: string, value: Input, signal?: AbortSignal): Promise<Result> {
    return this.transport.request<Result>({
      method: 'PUT', path: configurationPath(this.kind, id), signal,
      requestBody: { kind: 'json', value, schema: this.input }, outputSchema: this.result(id)
    });
  }
}

export class ConnectorConfigurationRoute implements ConnectorConfiguration {
  readonly native: ConnectorConfiguration['native'];
  readonly portable: ConnectorConfiguration['portable'];
  readonly downstream_mcp: ConnectorConfiguration['downstream_mcp'];

  constructor(transport: Transport, shared: { requireShared(id: string): Promise<void> }) {
    this.native = new CheckedConfigurationRoute(
      transport, 'native', saveConnectorConfigurationRequestSchema,
      (id) => connectorConfigurationApiResponseSchema.refine((form) => form.connector.id === id),
      (id) => savedConnectorConfigurationSchema.refine((receipt) => receipt.connector_id === id).transform(() => undefined)
    );
    const portableForm = (id: string): typeof portableConnectorConfigurationSchema =>
      portableConnectorConfigurationSchema.refine((form) => form.connector.connector_id === id);
    this.portable = new CheckedConfigurationRoute(transport, 'portable', portableConfigurationInputSchema, portableForm, portableForm);
    this.downstream_mcp = {
      async replace(id, value, signal) {
        const path = configurationPath('downstream_mcp', id);
        await shared.requireShared(id);
        return transport.request({
          method: 'PUT', path, signal,
          requestBody: { kind: 'json', value, schema: downstreamMcpConnectorConfigurationInputSchema },
          outputSchema: downstreamMcpConnectorConfigurationSchema
        });
      }
    };
  }
}
