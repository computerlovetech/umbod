import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { InternalProvider, InternalProviders, ToolExposureAdapter } from '#lib/admin/tool-exposure.js';

export class InternalProvidersState {
  private request?: AbortController;
  providers = $state.raw<readonly InternalProvider[]>([]);
  status = $state<'loading' | 'ready' | 'failed' | 'denied' | 'expired'>('loading');
  allowed = $derived(this.status !== 'denied' && this.status !== 'expired');
  editor = $state.raw<{ provider: InternalProvider; adapter: ToolExposureAdapter }>();

  constructor(private readonly api: InternalProviders) {}

  load = async (): Promise<void> => {
    if (this.request || !this.allowed) return;
    const controller = new AbortController();
    this.request = controller;
    this.status = 'loading';
    try {
      const providers = await this.api.list(controller.signal);
      if (controller.signal.aborted) return;
      this.providers = providers;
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
    this.close();
    return true;
  };

  open = (provider: InternalProvider): void => {
    if (this.status !== 'ready' || !this.providers.includes(provider)) return;
    this.editor = { provider, adapter: this.api.exposure(provider) };
  };

  close = (): void => {
    this.editor = undefined;
  };

  dispose = (): void => {
    this.request?.abort();
    this.request = undefined;
    this.providers = [];
    this.close();
  };
}
