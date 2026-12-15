import type { ConnectorKind } from './capability-descriptions';
import { publicationCommandSchema, publicationReceiptSchema, type ConnectorPublication, type PublicationAction } from './connector-publication';
import { SchemaValidationError, type Transport } from './infrastructure/transport';

export class ConnectorPublicationRoute implements ConnectorPublication {
  constructor(private readonly transport: Transport) {}

  async change(kind: ConnectorKind, id: string, action: PublicationAction, signal?: AbortSignal): ReturnType<ConnectorPublication['change']> {
    const command = publicationCommandSchema.safeParse({ kind, id, action });
    if (!command.success) throw new SchemaValidationError('outbound', command.error.issues);
    return this.transport.request({
      method: 'POST', path: `/admin/connectors/${kind}/${encodeURIComponent(id)}/${action}`, signal,
      outputSchema: publicationReceiptSchema.refine((receipt) =>
        receipt.connector_id === id && receipt.publication_status === (action === 'publish' ? 'published' : 'unpublished')
      )
    });
  }
}
