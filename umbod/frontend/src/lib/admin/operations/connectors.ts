import { resolve } from '$app/paths';
import { formText, hasFileInTextField } from '../form-data-text';
import { operationFailure, operationRedirect, type BrowserOperation, type BrowserOperations } from './contracts';
import { capabilityOperations } from './capabilities';
import { checkConnectorConfiguration, saveConnectorConfiguration } from '#lib/admin/connectors-api.js';
import { createConfigurationBody, createFailureValues, getSecretFields } from '#lib/admin/connectors-forms.js';
import type { PublicationAction } from '../connector-publication';
import { HttpError, isOperationalError } from '../infrastructure/transport';

type ConnectorConfigurationActionInput = {
  connectorId: string;
  configuration: Record<string, string>;
  values: Record<string, string>;
};

function publication(action: PublicationAction): BrowserOperation {
  return async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const id = formText(data, 'connectorId');
    try {
      const { publication_status: status } = await api.publication.change('native', id, action);
      return { status, successMessage: `${id} was ${status} successfully` };
    } catch (error) {
      if (!isOperationalError(error)) throw error;
      const body: unknown = error instanceof HttpError ? error.body : null;
      const errorMessage = body && typeof body === 'object' && 'message' in body && typeof body.message === 'string'
        ? body.message : `Connector could not be ${action}ed`;
      return { status: 'failed', errorMessage };
    }
  };
}

export const connectorsOperations: BrowserOperations = {
  publish: publication('publish'),
  unpublish: publication('unpublish'),
  ...capabilityOperations('native'),
  checkConfiguration: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const { connectorId, configuration, values } = connectorConfigurationActionInput(data);
    const result = await checkConnectorConfiguration(api.configuration.native, connectorId, configuration);

    if (result.status === 'valid') {
      return { status: 'check-valid', connectorId, successMessage: 'Configuration check passed', values };
    }

    if (result.status === 'invalid') {
      return { status: 'check-invalid', connectorId, errorMessage: result.message, fieldMessages: result.fieldMessages, values };
    }

    return { status: 'failed', connectorId, errorMessage: result.errorMessage, values };
  },
  saveConfigurationAndReturn: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const { connectorId, configuration, values } = connectorConfigurationActionInput(data);
    const result = await saveConnectorConfiguration(api.configuration.native, connectorId, configuration);
    if (result.status === 'failed') return { status: 'failed', connectorId, errorMessage: result.errorMessage, values };
    return operationRedirect(resolve(`admin/connectors?configured=${encodeURIComponent(connectorId)}`));
  },
  saveConfiguration: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const { connectorId, configuration, values } = connectorConfigurationActionInput(data);
    const result = await saveConnectorConfiguration(api.configuration.native, connectorId, configuration);

    if (result.status === 'failed') {
      return { status: 'failed', connectorId, errorMessage: result.errorMessage, values };
    }

    return { status: 'saved', connectorId, successMessage: `${connectorId} was configured successfully` };
  }
};

function invalidConnector(): ReturnType<typeof operationFailure> {
  return operationFailure(422, { status: 'invalid', message: 'Choose a connector.' });
}

function connectorConfigurationActionInput(formData: FormData): ConnectorConfigurationActionInput {
  const connectorId = formText(formData, 'connectorId');
  const secretFields = getSecretFields(formData);
  return {
    connectorId,
    configuration: createConfigurationBody(formData, secretFields),
    values: createFailureValues(formData, secretFields)
  };
}
