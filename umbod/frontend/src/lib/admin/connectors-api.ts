import { HttpError, isOperationalError, SchemaValidationError } from './infrastructure/transport';
import {
  formatConnectorConfigurationError,
  mapConnectorConfigurationApiResponse,
  type ConnectorConfigurationFailedPageData,
  type ConnectorConfigurationPageData
} from './connectors';
import type { ConnectorConfiguration } from './connector-configuration';

type NativeConfiguration = ConnectorConfiguration['native'];

type SaveConnectorConfigurationResult = { status: 'saved' } | { status: 'failed'; errorMessage: string };

type CheckConnectorConfigurationResult =
  | { status: 'valid' }
  | { status: 'invalid'; message: string; fieldMessages: Record<string, string> }
  | { status: 'failed'; errorMessage: string };

const configurationLoadFailure: ConnectorConfigurationFailedPageData = {
  status: 'failed',
  message: 'Connector configuration could not be loaded'
};

export async function loadConnectorConfiguration(api: NativeConfiguration, connectorId: string): Promise<ConnectorConfigurationPageData> {
  try {
    const apiResponse = await api.get(connectorId);
    return mapConnectorConfigurationApiResponse(apiResponse);
  } catch (error) {
    if (!isOperationalError(error) && !(error instanceof SchemaValidationError && error.direction === 'inbound')) throw error;
    return configurationLoadFailure;
  }
}

export async function saveConnectorConfiguration(
  api: NativeConfiguration,
  connectorId: string,
  configuration: Record<string, string>,
  revision?: string
): Promise<SaveConnectorConfigurationResult> {
  try {
    await api.replace(connectorId, { configuration, ...(revision ? { expected_revision: revision } : {}) });
    return { status: 'saved' };
  } catch (error) {
    if (error instanceof HttpError) {
      return { status: 'failed', errorMessage: formatConnectorConfigurationError(error.body) };
    }
    if (!isOperationalError(error) && !(error instanceof SchemaValidationError && error.direction === 'inbound')) throw error;
    return { status: 'failed', errorMessage: 'Connector configuration could not be saved' };
  }
}

export async function checkConnectorConfiguration(
  api: NativeConfiguration,
  connectorId: string,
  configuration: Record<string, string>,
  revision?: string
): Promise<CheckConnectorConfigurationResult> {
  try {
    const result = await api.validate(connectorId, { configuration, ...(revision ? { expected_revision: revision } : {}) });
    if (result.valid) {
      return { status: 'valid' };
    }
    return {
      status: 'invalid',
      message: result.message ?? 'Connector configuration check failed',
      fieldMessages: result.field_messages ?? {}
    };
  } catch (error) {
    if (error instanceof HttpError) {
      return { status: 'failed', errorMessage: formatConnectorConfigurationError(error.body) };
    }
    if (!isOperationalError(error)) throw error;
    return { status: 'failed', errorMessage: 'Connector configuration could not be checked' };
  }
}
