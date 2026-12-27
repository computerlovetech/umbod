import { ConnectorInventoryRoute } from '../connector-inventory-api';
import type { Transport } from '../infrastructure/transport.js';
import { BindingReviewsRoute } from './binding-reviews-route.js';
import { credentialFailure } from './credential-failure.js';
import { sdkConnectorRuntimeSchema, type SdkConnectorRuntime } from './domain/schemas.js';
import {
  sdkActiveRevisionSchema, sdkRevisionApplySchema, sdkRevisionPairSchema, sdkRevisionReceiptSchema,
  sdkRevisionReportSchema, sdkRevisionStatusSchema,
  type SdkActiveRevision, type SdkRevisionApply, type SdkRevisionPair, type SdkRevisionReceipt,
  type SdkRevisionReport, type SdkRevisionStatus
} from './domain/revision.js';
import type { ConnectorPublication } from '../connector-publication';
import { ConnectorPublicationRoute } from '../connector-publication-api';
import { ConnectorCapabilitiesRoute } from '../connector-capabilities-api';
import type { SdkCapabilities, SdkConnectors } from './port.js';

const path = '/admin/connectors/sdk';

function connectorPath(id: string): string {
  return `${path}/${encodeURIComponent(id)}`;
}

export class SdkConnectorsRoute implements SdkConnectors {
  readonly bindingReviews: BindingReviewsRoute;

  constructor(
    private readonly transport: Transport,
    readonly configuration: SdkConnectors['configuration'],
    readonly capabilities: SdkCapabilities = new ConnectorCapabilitiesRoute(transport),
    readonly publication: ConnectorPublication = new ConnectorPublicationRoute(transport),
    readonly inventory: SdkConnectors['inventory'] = new ConnectorInventoryRoute(transport)
  ) {
    this.bindingReviews = new BindingReviewsRoute(transport);
  }

  getActiveRevision(id: string, signal: AbortSignal): Promise<SdkActiveRevision> {
    return this.transport.request({
      method: 'GET', path: `${connectorPath(id)}/revision`, signal, outputSchema: sdkActiveRevisionSchema
    });
  }

  getRevisionStatus(id: string, signal: AbortSignal): Promise<SdkRevisionStatus> {
    return this.transport.request({
      method: 'GET', path: `${connectorPath(id)}/revision/status`, signal, outputSchema: sdkRevisionStatusSchema
    });
  }

  inspectRevision(id: string, value: SdkRevisionPair, signal: AbortSignal): Promise<SdkRevisionReport> {
    return this.transport.request({
      method: 'POST', path: `${connectorPath(id)}/revision/inspect`, signal,
      requestBody: { kind: 'json', value, schema: sdkRevisionPairSchema },
      outputSchema: sdkRevisionReportSchema
    });
  }

  applyRevision(id: string, value: SdkRevisionApply, signal: AbortSignal): Promise<SdkRevisionReceipt> {
    return this.transport.request({
      method: 'POST', path: `${connectorPath(id)}/revision/apply`, signal, redirect: 'error',
      requestBody: { kind: 'json', value, schema: sdkRevisionApplySchema },
      outputSchema: sdkRevisionReceiptSchema
    }).catch(credentialFailure);
  }

  getRuntime(id: string, signal: AbortSignal): Promise<SdkConnectorRuntime> {
    return this.transport.request({ method: 'GET', path: `${connectorPath(id)}/runtime`, signal, outputSchema: sdkConnectorRuntimeSchema });
  }
}
