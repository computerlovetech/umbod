import type { z } from 'zod';
import type { ConnectorKind } from './capability-descriptions';
import type { ConnectorConfiguration } from './connector-configuration';
import { connectorTargetSchema } from './connector-target';
import { configurationFor, configurationInputSchema, nativeConfigurationInputSchema } from './configuration-contract';
import { connectorConfigurationCheckResultSchema, type ConnectorConfigurationCheckResult } from './connectors';
import { downstreamMcpConfigurationChangesSchema, downstreamMcpConnectorConfigurationSchema } from './downstream-mcp-connectors';
import { SchemaValidationError, type Transport } from './infrastructure/transport';
import { credentialFailure } from './portable-connectors/credential-failure';
import { portableConfigurationChangesSchema, portableConfigurationFor } from './portable-connectors/domain/schemas';

function configurationPath(kind: ConnectorKind, id: string): string {
  const request = connectorTargetSchema.safeParse({ kind, id });
  if (!request.success) throw new SchemaValidationError('outbound', request.error.issues);
  return `/admin/connectors/${kind}/${encodeURIComponent(id)}/configuration`;
}

class CheckedConfigurationRoute<Input, Detail, Changes, Result> {
  constructor(
    private readonly transport: Transport,
    private readonly kind: 'native' | 'portable',
    private readonly input: z.ZodType<Input>,
    private readonly detail: (id: string) => z.ZodType<Detail>,
    readonly replace: (id: string, value: Changes, signal?: AbortSignal) => Promise<Result>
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
}

export class ConnectorConfigurationRoute implements ConnectorConfiguration {
  readonly native: ConnectorConfiguration['native'];
  readonly portable: ConnectorConfiguration['portable'];
  readonly downstream_mcp: ConnectorConfiguration['downstream_mcp'];

  constructor(transport: Transport, shared: { requireShared(id: string): Promise<void> }) {
    this.native = new CheckedConfigurationRoute(
      transport, 'native', nativeConfigurationInputSchema,
      (id) => configurationFor('native', id, false),
      (id, value, signal) => transport.request<void>({
        method: 'PUT', path: configurationPath('native', id), signal,
        requestBody: { kind: 'json', value, schema: nativeConfigurationInputSchema },
        outputSchema: configurationFor('native', id, true).transform(() => undefined)
      })
    );
    this.portable = new CheckedConfigurationRoute(
      transport, 'portable', configurationInputSchema,
      (id) => portableConfigurationFor(id, false),
      (id, value, signal) => transport.request({
        method: 'PUT', path: configurationPath('portable', id), signal, redirect: 'error', expectedStatus: 200,
        requestBody: { kind: 'json', value, schema: portableConfigurationChangesSchema },
        outputSchema: portableConfigurationFor(id, value.configuration !== undefined)
      }).catch(credentialFailure)
    );
    this.downstream_mcp = {
      async replace(id, value, signal) {
        const path = configurationPath('downstream_mcp', id);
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
          outputSchema: configurationFor('downstream_mcp', id, true).transform((form): unknown => ({
            ...form.values, header_type: form.values.header_type ?? 'bearer',
            custom_header_name: form.values.custom_header_name ?? null,
            authorization_mode: 'shared', credential_configured: form.configured_secrets.includes('bearer_token')
          })).pipe(downstreamMcpConnectorConfigurationSchema)
        });
      }
    };
  }
}
