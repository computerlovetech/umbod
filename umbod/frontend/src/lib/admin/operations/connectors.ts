import { resolve } from '$app/paths';
import { formText, hasFileInTextField } from '../form-data-text';
import { operationFailure, operationRedirect, type BrowserOperations } from './contracts';
import { capabilityOperations } from './capabilities';
import { checkConnectorConfiguration, publishConnector, saveConnectorConfiguration, unpublishConnector } from '#lib/admin/connectors-api.js';
import { createConfigurationBody, createFailureValues, getSecretFields } from '#lib/admin/connectors-forms.js';

type ConnectorConfigurationActionInput = {
  connectorId: string;
  configuration: Record<string, string>;
  values: Record<string, string>;
};

export const connectorsOperations: BrowserOperations = {
  publish: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    return publishConnector(api.connectors, formText(data, 'connectorId'));
  },
  unpublish: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    return unpublishConnector(api.connectors, formText(data, 'connectorId'));
  },
  ...capabilityOperations('native'),
  checkConfiguration: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const { connectorId, configuration, values } = connectorConfigurationActionInput(data);
    const result = await checkConnectorConfiguration(api.connectors, connectorId, configuration);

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
    const result = await saveConnectorConfiguration(api.connectors, connectorId, configuration);
    if (result.status === 'failed') return { status: 'failed', connectorId, errorMessage: result.errorMessage, values };
    return operationRedirect(resolve(`admin/connectors?configured=${encodeURIComponent(connectorId)}`));
  },
  saveConfiguration: async (api, data) => {
    if (hasFileInTextField(data, 'connectorId')) return invalidConnector();
    const { connectorId, configuration, values } = connectorConfigurationActionInput(data);
    const result = await saveConnectorConfiguration(api.connectors, connectorId, configuration);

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
