import type { z } from 'zod';
import type { ConnectorConfigurationApiResponse, ConnectorConfigurationCheckResult, SaveConnectorConfigurationRequest } from './connectors';
import type { downstreamMcpConnectorConfigurationSchema, DownstreamMcpConnectorConfigurationInput } from './downstream-mcp-connectors';
import type { PortableConfigurationChanges, PortableConfigurationInput, PortableConnectorConfiguration } from './portable-connectors/domain/schemas';

interface WritableConfiguration<Input, Result> {
  replace(id: string, value: Input, signal?: AbortSignal): Promise<Result>;
}

interface CheckedConfiguration<Input, Detail, Result, Changes = Input> extends WritableConfiguration<Changes, Result> {
  get(id: string, signal?: AbortSignal): Promise<Detail>;
  validate(id: string, value: Input, signal?: AbortSignal): Promise<ConnectorConfigurationCheckResult>;
}

export interface ConnectorConfiguration {
  readonly native: CheckedConfiguration<SaveConnectorConfigurationRequest, ConnectorConfigurationApiResponse, void>;
  readonly portable: CheckedConfiguration<PortableConfigurationInput, PortableConnectorConfiguration, PortableConnectorConfiguration, PortableConfigurationChanges>;
  readonly downstream_mcp: WritableConfiguration<DownstreamMcpConnectorConfigurationInput, z.infer<typeof downstreamMcpConnectorConfigurationSchema>>;
}
