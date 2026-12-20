import { HttpError, type Transport } from './infrastructure/transport';
import {
  exposureConflictSchema, exposureRejectionSchema, exposureResponseSchema, internalProvidersSchema, setToolExposureSchema,
  supportsPolicy, type InternalProvider, type InternalProviders,
  ToolExposureConflictError, ToolExposureRejectedError, type Exposure, type ToolExposureAdapter
} from './tool-exposure';

function throwExposureError(error: unknown): never {
  if (error instanceof HttpError && error.status === 409) {
    const conflict = exposureConflictSchema.safeParse(error.body);
    if (conflict.success) throw new ToolExposureConflictError(conflict.data.detail.current);
  }
  if (error instanceof HttpError && (error.status === 422 || error.status === 409)) {
    const rejection = exposureRejectionSchema.safeParse(error.body);
    if (rejection.success) throw new ToolExposureRejectedError(rejection.data.detail.code);
  }
  throw error;
}

const providersPath = '/admin/system-settings/internal-providers';

export class InternalProvidersRoute implements InternalProviders {
  constructor(private readonly transport: Transport) {}

  async list(signal: AbortSignal): Promise<InternalProvider[]> {
    const response = await this.transport.request({
      method: 'GET', path: providersPath, signal, outputSchema: internalProvidersSchema
    });
    return response.providers;
  }

  exposure(provider: InternalProvider): ToolExposureAdapter {
    const path = providersPath + '/' + encodeURIComponent(provider.name) + '/exposure';
    const outputSchema = exposureResponseSchema.refine(({ exposure }) => supportsPolicy(provider, exposure.policy));
    const inputSchema = setToolExposureSchema.refine(({ policy }) => supportsPolicy(provider, policy));
    return {
      read: async (signal): Promise<Exposure> =>
        (await this.transport.request({ method: 'GET', path, signal, outputSchema })).exposure,
      save: async (body, signal, groupInstance): Promise<Exposure> => {
        try {
          const response = await this.transport.request({
            method: 'PATCH', path, signal, body, inputSchema, outputSchema, conditionalHeaders: { 'Group-Instance': groupInstance }
          });
          return response.exposure;
        } catch (error) {
          throwExposureError(error);
        }
      }
    };
  }
}
