import { z } from 'zod';
import type { configurationDocument, nativeConfigurationInputSchema } from './configuration-contract';
import { normalizeNullableToolOutputSchema } from './tool-output-schema';
import type { Capabilities } from './capability-contract';
import type { ToolOutputSchemaState, ToolParameter } from '#lib/components/domains/tools/presentation.js';
import { nullishOptional } from './infrastructure/schema';
import { mapJsonSchemaToToolParameters } from '#lib/components/domains/tools/json-schema-tool-parameters.js';

const connectorSourceSchema = z.enum(['built-in', 'user-supplied']);
const connectorPublicationStatusSchema = z.enum(['unconfigured', 'draft', 'published', 'unpublished']);
const connectorAvailableActionSchema = z.enum(['configure', 'publish', 'unpublish']);

type ConnectorSource = z.infer<typeof connectorSourceSchema>;
type ConnectorPublicationStatus = z.infer<typeof connectorPublicationStatusSchema>;
export type ConnectorToolActivationStatus = Capabilities<'tools'>['tools'][number]['activation_status'];

export const connectorApiItemSchema = z.object({
  id: z.string(),
  display_name: z.string(),
  description: z.string(),
  icon_data_url: nullishOptional(z.string().startsWith('data:image/svg+xml;base64,')),
  extension: z.object({
    source: connectorSourceSchema
  }).strict(),
  publication_status: connectorPublicationStatusSchema,
  available_actions: z.array(connectorAvailableActionSchema)
}).strict();


export const connectorConfigurationCheckResultSchema = z.object({
  valid: z.boolean(),
  message: nullishOptional(z.string()),
  field_messages: nullishOptional(z.record(z.string(), z.string()))
});

export type ConnectorApiItem = z.infer<typeof connectorApiItemSchema>;
export type ConnectorConfigurationApiResponse = z.infer<typeof configurationDocument>;
export type SaveConnectorConfigurationRequest = z.infer<typeof nativeConfigurationInputSchema>;
export type ConnectorConfigurationCheckResult = z.infer<typeof connectorConfigurationCheckResultSchema>;

export type ConnectorListItem = {
  id: string;
  name: string;
  description: string;
  iconDataUrl?: string;
  sourceLabel: string;
  configureHref: string;
  publicationStatus: string;
  isConfigured: boolean;
  canPublish: boolean;
  canUnpublish: boolean;
  tools: ConnectorTool[];
  configurationFields?: ConnectorConfigurationField[];
  configurationRevision?: string;
};

export type ConnectorConfigurationField = {
  name: string;
  label: string;
  inputType: 'text' | 'password';
  required: boolean;
  value: string;
  secretConfigured?: boolean;
  unsupported: boolean;
};

export type ConnectorConfigurationReadyPageData = {
  status: 'ready';
  connector: {
    id: string;
    name: string;
    configurationRevision?: string;
  };
  fields: ConnectorConfigurationField[];
  errorMessage: string | null;
};

export type ConnectorConfigurationFailedPageData = {
  status: 'failed';
  message: string;
};

export type ConnectorConfigurationPageData =
  | ConnectorConfigurationReadyPageData
  | ConnectorConfigurationFailedPageData;

export function changedToolActivations<T extends { name: string; activation_status: ConnectorToolActivationStatus }>(
  tools: T[], persisted: (tool: T) => ConnectorToolActivationStatus | undefined
): { operationName: string; activationStatus: ConnectorToolActivationStatus }[] {
  return tools.filter((tool) => persisted(tool) !== tool.activation_status)
    .map((tool) => ({ operationName: tool.name, activationStatus: tool.activation_status }));
}

type ConnectorTool = {
  operationName: string;
  label: string;
  description: string;
  parameters: ToolParameter[];
  outputSchema: ToolOutputSchemaState;
  activationStatus: ConnectorToolActivationStatus;
};

export type ConnectorDetailReadyPageData = {
  status: 'ready';
  connector: { id: string };
  tools: ConnectorTool[];
};

const connectorSourceLabels: Record<ConnectorSource, string> = {
  'built-in': 'Built-in',
  'user-supplied': 'User supplied'
};

const connectorPublicationStatusLabels: Record<ConnectorPublicationStatus, string> = {
  unconfigured: 'Unconfigured',
  draft: 'Draft',
  published: 'Published',
  unpublished: 'Unpublished'
};

export function mapConnectorApiItem(connector: ConnectorApiItem): ConnectorListItem {
  const publicationStatus = connector.publication_status;
  const availableActions = connector.available_actions;
  return {
    id: connector.id,
    name: connector.display_name,
    description: connector.description,
    ...(connector.icon_data_url ? { iconDataUrl: connector.icon_data_url } : {}),
    sourceLabel: connectorSourceLabels[connector.extension.source],
    configureHref: `/admin/connectors/${connector.id}/configuration`,
    publicationStatus: connectorPublicationStatusLabels[publicationStatus],
    isConfigured: publicationStatus !== 'unconfigured',
    canPublish: availableActions.includes('publish'),
    canUnpublish: availableActions.includes('unpublish'),
    tools: []
  };
}

export function mapConnectorTools(id: string, tools: Capabilities<'tools'>['tools']): ConnectorDetailReadyPageData {
  return {
    status: 'ready',
    connector: { id },
    tools: tools.map((tool) => ({
      operationName: tool.name,
      label: tool.title,
      description: tool.description,
      parameters: mapJsonSchemaToToolParameters(tool.input_schema),
      outputSchema: normalizeNullableToolOutputSchema(tool.output_schema),
      activationStatus: tool.activation_status
    }))
  };
}

export function mapConnectorConfigurationApiResponse(
  response: ConnectorConfigurationApiResponse
): ConnectorConfigurationReadyPageData {
  return {
    status: 'ready',
    connector: {
      id: response.resource.id,
      name: response.display_name,
      configurationRevision: response.revision
    },
    fields: Object.entries(response.schema.properties).map(([name, field]): ConnectorConfigurationField => ({
      name, label: formatFieldLabel(name), inputType: field.writeOnly ? 'password' : 'text',
      required: response.schema.required.includes(name), unsupported: false,
      value: field.writeOnly ? '' : String(response.values[name] ?? field.default ?? ''),
      ...(field.writeOnly ? { secretConfigured: response.configured_secrets.includes(name) } : {})
    })),
    errorMessage: null
  };
}

export function formatConnectorConfigurationError(body: unknown): string {
  if (isValidationDetailBody(body)) {
    return body.detail.map((detail) => `${formatValidationLocation(detail.loc)}: ${detail.msg}`).join(', ');
  }

  if (isMessageBody(body)) {
    return body.message;
  }

  return 'Connector configuration could not be saved';
}

export function formatFieldLabel(name: string): string {
  const label = name.replaceAll('_', ' ');
  return label.charAt(0).toUpperCase() + label.slice(1);
}

type ValidationDetail = {
  loc: unknown[];
  msg: string;
};

type ValidationDetailBody = {
  detail: ValidationDetail[];
};

type MessageBody = {
  message: string;
};

function isValidationDetailBody(body: unknown): body is ValidationDetailBody {
  return (
    typeof body === 'object' &&
    body !== null &&
    'detail' in body &&
    Array.isArray(body.detail) &&
    body.detail.every(
      (detail) =>
        typeof detail === 'object' &&
        detail !== null &&
        'loc' in detail &&
        Array.isArray(detail.loc) &&
        'msg' in detail &&
        typeof detail.msg === 'string'
    )
  );
}

function isMessageBody(body: unknown): body is MessageBody {
  return typeof body === 'object' && body !== null && 'message' in body && typeof body.message === 'string';
}

function formatValidationLocation(location: unknown[]): string {
  const fieldLocation = location.filter((part) => typeof part === 'string').at(-1);
  return fieldLocation ?? 'configuration';
}
