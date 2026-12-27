import { z } from 'zod';
import type { Capabilities } from './capability-contract';
import { nullishOptional } from './infrastructure/schema';

export const sdkGrantIdSchema = z.string().regex(/^sdk:[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/);

const svgPrefix = 'data:image/svg+xml;base64,';
const iconPayload = z.base64().min(1).max(4 * Math.ceil(16 * 1024 / 3));
export const managedIconSchema = z.string().startsWith(svgPrefix).refine((url) => iconPayload.safeParse(url.slice(svgPrefix.length)).success);

export const connectorPublicationStatusSchema = z.enum(['unconfigured', 'draft', 'published', 'unpublished']);
export const connectorAvailableActionsSchema = z.array(z.enum(['configure', 'publish', 'unpublish']));

type ConnectorPublicationStatus = z.infer<typeof connectorPublicationStatusSchema>;
type ConnectorToolActivationStatus = Capabilities<'tools'>['tools'][number]['activation_status'];

export const connectorConfigurationCheckResultSchema = z.object({
  valid: z.boolean(),
  message: nullishOptional(z.string()),
  field_messages: nullishOptional(z.record(z.string(), z.string()))
});

export type ConnectorConfigurationCheckResult = z.infer<typeof connectorConfigurationCheckResultSchema>;

export function changedToolActivations<T extends { name: string; activation_status: ConnectorToolActivationStatus }>(
  tools: T[], persisted: (tool: T) => ConnectorToolActivationStatus | undefined
): { operationName: string; activationStatus: ConnectorToolActivationStatus }[] {
  return tools.filter((tool) => persisted(tool) !== tool.activation_status)
    .map((tool) => ({ operationName: tool.name, activationStatus: tool.activation_status }));
}

export const connectorPublicationStatusLabels: Record<ConnectorPublicationStatus, string> = {
  unconfigured: 'Unconfigured',
  draft: 'Draft',
  published: 'Published',
  unpublished: 'Unpublished'
};
