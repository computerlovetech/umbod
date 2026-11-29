import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { PortableConnectorTools } from '#lib/admin/portable-connectors/domain/schemas.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';

type ToolsInventory = PortableConnectorTools | { status: 'loading' | 'missing' | 'failed' };

export class PortableToolsState {
  #inventory = $state.raw<ToolsInventory>({ status: 'loading' });
  #request: AbortController | undefined;

  constructor(private readonly connectorId: string, private readonly api: Pick<PortableConnectors, 'getTools'>) {}

  get inventory(): ToolsInventory { return this.#inventory; }

  load = async (): Promise<void> => {
    if (this.#request) return;
    const request = new AbortController();
    this.#request = request;
    this.#inventory = { status: 'loading' };
    try {
      const inventory = await this.api.getTools(this.connectorId, request.signal);
      if (!request.signal.aborted) this.#inventory = inventory;
    } catch (error) {
      if (!request.signal.aborted) {
        this.#inventory = { status: error instanceof HttpError && error.status === 404 ? 'missing' : 'failed' };
      }
    } finally {
      if (this.#request === request) this.#request = undefined;
    }
  };

  dispose = (): void => {
    this.#request?.abort();
    this.#request = undefined;
  };
}
