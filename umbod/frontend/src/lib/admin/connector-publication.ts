import { z } from 'zod';
import type { ConnectorKind } from './capability-descriptions';
import { connectorTargetSchema } from './connector-target';

export const publicationCommandSchema = connectorTargetSchema.extend({
  action: z.enum(['publish', 'unpublish'])
});

export const publicationReceiptSchema = z.strictObject({
  connector_id: z.string().min(1),
  publication_status: z.enum(['published', 'unpublished'])
});

export type PublicationAction = z.infer<typeof publicationCommandSchema>['action'];
type PublicationReceipt = z.infer<typeof publicationReceiptSchema>;

export interface ConnectorPublication {
  change(kind: ConnectorKind, id: string, action: PublicationAction, signal?: AbortSignal): Promise<PublicationReceipt>;
}
