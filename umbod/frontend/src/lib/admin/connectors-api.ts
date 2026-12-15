import { HttpError, isOperationalError, type Transport } from './infrastructure/transport';
import {
  connectorApiResponseSchema,
  connectorConfigurationApiResponseSchema,
  connectorConfigurationCheckResultSchema,
  formatConnectorConfigurationError,
  mapConnectorConfigurationApiResponse,
  saveConnectorConfigurationRequestSchema,
  type ConnectorConfigurationFailedPageData,
  type ConnectorConfigurationPageData,
  type SaveConnectorConfigurationRequest
} from './connectors';
export type PublicationActionResult =
  | { status: 'published'; successMessage: string }
  | { status: 'unpublished'; successMessage: string }
  | { status: 'failed'; errorMessage: string };

export type SaveConnectorConfigurationResult = { status: 'saved' } | { status: 'failed'; errorMessage: string };

export type CheckConnectorConfigurationResult =
  | { status: 'valid' }
  | { status: 'invalid'; message: string; fieldMessages: Record<string, string> }
  | { status: 'failed'; errorMessage: string };

function connectorPath(connectorId: string): string {
  return `/admin/connectors/catalog/${encodeURIComponent(connectorId)}`;
}

class ConnectorsRoute {
  constructor(private readonly transport: Transport) {}

  list() {
    return this.transport.request({ method: 'GET', path: '/admin/connectors/catalog', outputSchema: connectorApiResponseSchema });
  }

  getConfiguration(connectorId: string) {
    return this.transport.request({
      method: 'GET',
      path: `${connectorPath(connectorId)}/configuration`,
      outputSchema: connectorConfigurationApiResponseSchema
    });
  }

  saveConfiguration(connectorId: string, body: SaveConnectorConfigurationRequest): Promise<void> {
    return this.transport.request({
      method: 'PUT',
      path: `${connectorPath(connectorId)}/configuration`,
      body,
      inputSchema: saveConnectorConfigurationRequestSchema
    });
  }

  checkConfiguration(connectorId: string, body: SaveConnectorConfigurationRequest) {
    return this.transport.request({
      method: 'POST',
      path: `${connectorPath(connectorId)}/configuration/validations`,
      body,
      inputSchema: saveConnectorConfigurationRequestSchema,
      outputSchema: connectorConfigurationCheckResultSchema
    });
  }

  publish(connectorId: string): Promise<void> {
    return this.transport.request({ method: 'PUT', path: `${connectorPath(connectorId)}/publication` });
  }

  unpublish(connectorId: string): Promise<void> {
    return this.transport.request({ method: 'DELETE', path: `${connectorPath(connectorId)}/publication` });
  }
}

export class ConnectorsApi {
  readonly connectors: ConnectorsRoute;

  constructor(transport: Transport) {
    this.connectors = new ConnectorsRoute(transport);
  }
}

const configurationLoadFailure: ConnectorConfigurationFailedPageData = {
  status: 'failed',
  message: 'Connector configuration could not be loaded'
};

export async function loadConnectorConfiguration(api: ConnectorsApi, connectorId: string): Promise<ConnectorConfigurationPageData> {
  try {
    const apiResponse = await api.connectors.getConfiguration(connectorId);
    return mapConnectorConfigurationApiResponse(apiResponse);
  } catch (error) {
    if (!isOperationalError(error)) throw error;
    return configurationLoadFailure;
  }
}

export async function publishConnector(api: ConnectorsApi, connectorId: string): Promise<PublicationActionResult> {
  try {
    await api.connectors.publish(connectorId);
    return { status: 'published', successMessage: `${connectorName(connectorId)} was published successfully` };
  } catch (error) {
    if (!isOperationalError(error)) throw error;
    return { status: 'failed', errorMessage: publicationErrorMessage(error) };
  }
}

export async function unpublishConnector(api: ConnectorsApi, connectorId: string): Promise<PublicationActionResult> {
  try {
    await api.connectors.unpublish(connectorId);
    return { status: 'unpublished', successMessage: `${connectorName(connectorId)} was unpublished successfully` };
  } catch (error) {
    if (!isOperationalError(error)) throw error;
    return { status: 'failed', errorMessage: publicationErrorMessage(error) };
  }
}

export async function saveConnectorConfiguration(
  api: ConnectorsApi,
  connectorId: string,
  configuration: Record<string, string>
): Promise<SaveConnectorConfigurationResult> {
  try {
    await api.connectors.saveConfiguration(connectorId, { configuration });
    return { status: 'saved' };
  } catch (error) {
    if (error instanceof HttpError) {
      return { status: 'failed', errorMessage: formatConnectorConfigurationError(error.body) };
    }
    if (!isOperationalError(error)) throw error;
    return { status: 'failed', errorMessage: 'Connector configuration could not be saved' };
  }
}

export async function checkConnectorConfiguration(
  api: ConnectorsApi,
  connectorId: string,
  configuration: Record<string, string>
): Promise<CheckConnectorConfigurationResult> {
  try {
    const result = await api.connectors.checkConfiguration(connectorId, { configuration });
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

function connectorName(connectorId: string): string {
  return connectorId;
}

function publicationErrorMessage(error: unknown): string {
  if (error instanceof HttpError && isMessageBody(error.body)) {
    return error.body.message;
  }
  return 'Connector could not be published';
}

function isMessageBody(body: unknown): body is { message: string } {
  return typeof body === 'object' && body !== null && 'message' in body && typeof body.message === 'string';
}
