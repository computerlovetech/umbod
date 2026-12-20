import { HttpError, isOperationalError, SchemaValidationError } from './infrastructure/transport';
import {
  mapConnectorConfigurationApiResponse,
  type ConnectorConfigurationFailedPageData,
  type ConnectorConfigurationPageData
} from './connectors';
import { checkUnavailableSchema, freshCredentialsRequiredSchema } from './configuration-contract';
import type { ConnectorConfiguration } from './connector-configuration';

type NativeConfiguration = ConnectorConfiguration['native'];

const unconfirmed = 'Could not confirm the save. Reload the configuration before trying again.';

type ConfigurationFailure = { status: 'failed'; errorMessage: string; reloadRequired: boolean };

function configurationFailure(error: HttpError, saving: boolean): ConfigurationFailure {
  if (error.status === 409) return { status: 'failed', errorMessage: 'Configuration changed. Reload before editing again.', reloadRequired: true };
  if (error.status === 422 && freshCredentialsRequiredSchema.safeParse(error.body).success) {
    return { status: 'failed', errorMessage: 'Re-enter credentials to use the changed settings, or restore the saved settings.', reloadRequired: false };
  }
  if (error.status === 400 || error.status === 422) return { status: 'failed', errorMessage: 'Check the settings and credentials, then try again.', reloadRequired: false };
  if (error.status === 503 && checkUnavailableSchema.safeParse(error.body).success) {
    return { status: 'failed', errorMessage: 'Configuration check is unavailable. Try again later.', reloadRequired: false };
  }
  return { status: 'failed', errorMessage: saving ? unconfirmed : 'Connector configuration could not be checked', reloadRequired: saving };
}

type SaveConnectorConfigurationResult = { status: 'saved' } | ConfigurationFailure;

type CheckConnectorConfigurationResult =
  | { status: 'valid' }
  | { status: 'invalid'; message: string; fieldMessages: Record<string, string> }
  | ConfigurationFailure;

const configurationLoadFailure: ConnectorConfigurationFailedPageData = {
  status: 'failed',
  message: 'Connector configuration could not be loaded'
};

export async function loadConnectorConfiguration(api: NativeConfiguration, connectorId: string, signal?: AbortSignal): Promise<ConnectorConfigurationPageData> {
  try {
    const apiResponse = await api.get(connectorId, signal);
    return mapConnectorConfigurationApiResponse(apiResponse);
  } catch (error) {
    if (!isOperationalError(error) && !(error instanceof SyntaxError) && !(error instanceof SchemaValidationError && error.direction === 'inbound')) throw error;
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
    if (error instanceof HttpError) return configurationFailure(error, true);
    if (!isOperationalError(error) && !(error instanceof SchemaValidationError && error.direction === 'inbound')) throw error;
    return { status: 'failed', errorMessage: unconfirmed, reloadRequired: true };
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
      return configurationFailure(error, false);
    }
    if (!isOperationalError(error)) throw error;
    return { status: 'failed', errorMessage: 'Connector configuration could not be checked', reloadRequired: false };
  }
}
