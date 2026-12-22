import { ConnectorInventoryRoute } from '../connector-inventory-api';
import type { Transport } from '../infrastructure/transport.js';
import { BindingReviewsRoute } from './binding-reviews-route.js';
import { credentialFailure } from './credential-failure.js';
import { portableConnectorRuntimeSchema, type PortableConnectorRuntime } from './domain/schemas.js';
import {
  portableActiveRevisionSchema, portableRevisionApplySchema, portableRevisionPairSchema, portableRevisionReceiptSchema,
  portableRevisionReportSchema, portableRevisionStatusSchema,
  type PortableActiveRevision, type PortableRevisionApply, type PortableRevisionPair, type PortableRevisionReceipt,
  type PortableRevisionReport, type PortableRevisionStatus
} from './domain/revision.js';
import type { ConnectorPublication } from '../connector-publication';
import { ConnectorPublicationRoute } from '../connector-publication-api';
import { ConnectorCapabilitiesRoute } from '../connector-capabilities-api';
import type { PortableCapabilities, PortableConnectors } from './port.js';

const path = '/admin/connectors/portable';

function connectorPath(id: string): string {
  return `${path}/${encodeURIComponent(id)}`;
}

export class PortableConnectorsRoute implements PortableConnectors {
  readonly bindingReviews: BindingReviewsRoute;

  constructor(
    private readonly transport: Transport,
    readonly configuration: PortableConnectors['configuration'],
    readonly capabilities: PortableCapabilities = new ConnectorCapabilitiesRoute(transport),
    readonly publication: ConnectorPublication = new ConnectorPublicationRoute(transport),
    readonly inventory: PortableConnectors['inventory'] = new ConnectorInventoryRoute(transport)
  ) {
    this.bindingReviews = new BindingReviewsRoute(transport);
  }

  getActiveRevision(id: string, signal: AbortSignal): Promise<PortableActiveRevision> {
    return this.transport.request({
      method: 'GET', path: `${connectorPath(id)}/revision`, signal, outputSchema: portableActiveRevisionSchema
    });
  }

  getRevisionStatus(id: string, signal: AbortSignal): Promise<PortableRevisionStatus> {
    return this.transport.request({
      method: 'GET', path: `${connectorPath(id)}/revision/status`, signal, outputSchema: portableRevisionStatusSchema
    });
  }

  inspectRevision(id: string, value: PortableRevisionPair, signal: AbortSignal): Promise<PortableRevisionReport> {
    return this.transport.request({
      method: 'POST', path: `${connectorPath(id)}/revision/inspect`, signal,
      requestBody: { kind: 'json', value, schema: portableRevisionPairSchema },
      outputSchema: portableRevisionReportSchema
    });
  }

  applyRevision(id: string, value: PortableRevisionApply, signal: AbortSignal): Promise<PortableRevisionReceipt> {
    return this.transport.request({
      method: 'POST', path: `${connectorPath(id)}/revision/apply`, signal, redirect: 'error',
      requestBody: { kind: 'json', value, schema: portableRevisionApplySchema },
      outputSchema: portableRevisionReceiptSchema
    }).catch(credentialFailure);
  }

  getRuntime(id: string, signal: AbortSignal): Promise<PortableConnectorRuntime> {
    return this.transport.request({ method: 'GET', path: `${connectorPath(id)}/runtime`, signal, outputSchema: portableConnectorRuntimeSchema });
  }
}
