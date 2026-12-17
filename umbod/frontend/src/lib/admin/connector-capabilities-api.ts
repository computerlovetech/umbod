import { throwExposureError } from './tool-exposure-api';
import { CapabilityDescriptionConflictError, revisionConflictEnvelopeSchema, type ConnectorKind } from './capability-descriptions';
import {
  capabilitiesSchema, capabilityPatchSchema, capabilitySelectionSchema,
  type Capabilities, type CapabilityPatch, type CapabilitySection, type ConnectorCapabilities
} from './capability-contract';
import { HttpError, SchemaValidationError, type Transport } from './infrastructure/transport';

function path(kind: ConnectorKind, id: string, include: readonly CapabilitySection[]): string {
  const selection = capabilitySelectionSchema.safeParse({ kind, id, include });
  if (!selection.success) throw new SchemaValidationError('outbound', selection.error.issues);
  const query = new URLSearchParams();
  for (const section of include) query.append('include', section);
  return `/admin/connectors/${kind}/${encodeURIComponent(id)}/capabilities${query.size ? '?' + query.toString() : ''}`;
}

export class ConnectorCapabilitiesRoute implements ConnectorCapabilities {
  constructor(private readonly transport: Transport) {}

  get<const S extends readonly CapabilitySection[] = []>(kind: ConnectorKind, id: string, include?: S, signal?: AbortSignal): Promise<Capabilities<number extends S['length'] ? never : S[number]>>;
  async get(kind: ConnectorKind, id: string, include: readonly CapabilitySection[] = [], signal?: AbortSignal): Promise<Capabilities> {
    return this.transport.request({ method: 'GET', path: path(kind, id, include), signal, outputSchema: capabilitiesSchema(kind, id, include) });
  }

  patch<const S extends readonly CapabilitySection[] = []>(kind: ConnectorKind, id: string, body: CapabilityPatch, include?: S, signal?: AbortSignal): Promise<Capabilities<number extends S['length'] ? never : S[number]>>;
  async patch(kind: ConnectorKind, id: string, body: CapabilityPatch, include: readonly CapabilitySection[] = [], signal?: AbortSignal): Promise<Capabilities> {
    try {
      return await this.transport.request({
        method: 'PATCH', path: path(kind, id, include), signal, body, inputSchema: capabilityPatchSchema,
        outputSchema: capabilitiesSchema(kind, id, include)
      });
    } catch (error) {
      if (error instanceof HttpError && error.status === 409) {
        const current = revisionConflictEnvelopeSchema.safeParse(error.body).data?.detail.current;
        if (current?.connector_kind === kind && current.connector_id === id) throw new CapabilityDescriptionConflictError(current);
      }
      if (body.operations.some((op) => op.operation === 'set_tool_exposure')) throwExposureError(error);
      throw error;
    }
  }
}
