import type { z } from 'zod';
import type { ConnectorConfigurationCheckResult } from './connectors';
import type { downstreamMcpConnectorConfigurationSchema, DownstreamMcpConfigurationChanges } from './downstream-mcp-connectors';
import type { ConnectionTestResult, SdkConfigurationInput, SdkConnectorConfiguration } from './sdk-connectors/domain/schemas';

export interface ConnectorConfiguration {
  readonly sdk: {
    get(id: string, signal?: AbortSignal): Promise<SdkConnectorConfiguration>;
    validate(id: string, value: SdkConfigurationInput, signal?: AbortSignal): Promise<ConnectorConfigurationCheckResult>;
    testConnection(id: string, revision: string, signal: AbortSignal): Promise<ConnectionTestResult>;
  };
  readonly downstream_mcp: {
    replace(id: string, value: DownstreamMcpConfigurationChanges, signal?: AbortSignal): Promise<z.infer<typeof downstreamMcpConnectorConfigurationSchema>>;
  };
}
