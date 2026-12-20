import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import { ToolExposureConflictError } from '#lib/admin/tool-exposure.js';
import type { Exposure, InternalProvider, InternalProviders, SetToolExposure, ToolExposureAdapter } from '#lib/admin/tool-exposure.js';

export class ProviderExposure implements ToolExposureAdapter {
  saved = $state.raw<Exposure>();
  policy = $derived(this.saved?.policy);

  constructor(readonly provider: InternalProvider, private readonly adapter: ToolExposureAdapter) {}

  async read(signal: AbortSignal): Promise<Exposure> {
    const exposure = await this.adapter.read(signal);
    if (!signal.aborted) this.saved = exposure;
    return exposure;
  }

  async save(command: SetToolExposure, signal: AbortSignal, groupInstance: string): Promise<Exposure> {
    try {
      const exposure = await this.adapter.save(command, signal, groupInstance);
      if (!signal.aborted) this.saved = exposure;
      return exposure;
    } catch (error) {
      if (!signal.aborted && error instanceof ToolExposureConflictError) this.saved = error.current;
      throw error;
    }
  }
}

export class ProviderCatalogue {
  private request?: AbortController;
  providers = $state.raw<readonly ProviderExposure[]>([]);
  status = $state<'loading' | 'ready' | 'failed' | 'denied' | 'expired'>('loading');
  allowed = $derived(this.status !== 'denied' && this.status !== 'expired');

  constructor(private readonly api: InternalProviders) {}

  load = async (): Promise<void> => {
    if (this.request || !this.allowed) return;
    const controller = new AbortController();
    this.request = controller;
    this.status = 'loading';
    try {
      const providers = await this.api.list(controller.signal);
      if (controller.signal.aborted) return;
      const rows = providers.map((provider) => new ProviderExposure(provider, this.api.exposure(provider)));
      const results = await Promise.allSettled(rows.map((row) => row.read(controller.signal)));
      if (controller.signal.aborted) return;
      for (const result of results) {
        if (result.status === 'rejected' && this.handleAccessLoss(result.reason)) return;
      }
      this.providers = rows;
      this.status = 'ready';
    } catch (error) {
      if (controller.signal.aborted) return;
      if (!this.handleAccessLoss(error)) this.status = 'failed';
    } finally {
      if (!controller.signal.aborted) this.request = undefined;
    }
  };

  handleAccessLoss = (error: unknown): boolean => {
    if (error instanceof AuthenticationRequiredError) this.status = 'expired';
    else if (error instanceof HttpError && error.status === 403) this.status = 'denied';
    else return false;
    this.providers = [];
    return true;
  };

  dispose = (): void => {
    this.request?.abort();
    this.request = undefined;
    this.providers = [];
  };
}
