import type { ConnectorCapabilities } from './capability-contract';
import type { ConnectorKind } from './capability-descriptions';
import { HttpError, type Transport } from './infrastructure/transport';
import {
  exposureConflictSchema, exposureRejectionSchema, exposureResponseSchema, setToolExposureSchema,
  ToolExposureConflictError, ToolExposureRejectedError, type Exposure, type SetToolExposure, type ToolExposureAdapter
} from './tool-exposure';

export function throwExposureError(error: unknown): never {
  if (error instanceof HttpError && error.status === 409) {
    const conflict = exposureConflictSchema.safeParse(error.body);
    if (conflict.success) throw new ToolExposureConflictError(conflict.data.detail.current);
  }
  if (error instanceof HttpError && error.status === 422) {
    const rejection = exposureRejectionSchema.safeParse(error.body);
    if (rejection.success) throw new ToolExposureRejectedError(rejection.data.detail.code);
  }
  throw error;
}

export function connectorExposure(api: ConnectorCapabilities, kind: ConnectorKind, id: string): ToolExposureAdapter {
  return {
    read: async (signal): Promise<Exposure> => (await api.get(kind, id, ['exposure'], signal)).exposure,
    save: async (command, signal): Promise<Exposure> =>
      (await api.patch(kind, id, { operations: [command] }, ['exposure'], signal)).exposure
  };
}

const providers = {
  filesystem: { path: '/admin/system-settings/filesystem', method: 'PATCH' },
  diagnostics: { path: '/admin/agent-behaviour/configuration', method: 'PUT' }
} as const;

export class InternalExposureRoute implements ToolExposureAdapter {
  constructor(private readonly transport: Transport, private readonly provider: keyof typeof providers) {}

  async read(signal: AbortSignal): Promise<Exposure> {
    const { path } = providers[this.provider];
    const response = await this.transport.request({
      method: 'GET', path: path + '?include=exposure', signal, outputSchema: exposureResponseSchema
    });
    return response.exposure;
  }

  async save(body: SetToolExposure, signal: AbortSignal): Promise<Exposure> {
    try {
      const response = await this.transport.request({
        ...providers[this.provider], signal, body, inputSchema: setToolExposureSchema, outputSchema: exposureResponseSchema
      });
      return response.exposure;
    } catch (error) {
      throwExposureError(error);
    }
  }
}
