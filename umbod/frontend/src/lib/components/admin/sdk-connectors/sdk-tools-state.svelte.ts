import { ToolCatalogState } from '#lib/components/admin/tools/tool-catalog-state.svelte.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { Capabilities } from '#lib/admin/capability-contract.js';
import { sdkSections, type SdkConnectors, type SdkInventory } from '#lib/admin/sdk-connectors/port.js';

type CatalogTool = Capabilities<'tools'>['tools'][number];
type ToolsInventory =
  | { status: 'available'; tools: CatalogTool[] }
  | { status: 'loading' | 'missing' | 'failed' | 'unavailable' };
export class SdkToolsState {
  #inventory = $state.raw<ToolsInventory>({ status: 'loading' });
  #request: AbortController | undefined;
  readonly listing = new ToolCatalogState(() => this.#inventory.status === 'available'
    ? this.#inventory.tools.map((tool) => ({ ...tool, activation_status: this.activationStatus(tool.name) }))
    : []);

  constructor(
    private readonly connectorId: string,
    private readonly api: Pick<SdkConnectors, 'capabilities'>,
    private readonly onInventory: (inventory: SdkInventory) => void,
    private readonly activationEnabled: (name: string) => boolean | undefined
  ) {}

  private activationStatus(name: string): 'enabled' | 'disabled' | undefined {
    const enabled = this.activationEnabled(name);
    if (enabled === undefined) return undefined;
    return enabled ? 'enabled' : 'disabled';
  }

  get inventory(): ToolsInventory { return this.#inventory; }
  get count(): number | undefined {
    return this.#inventory.status === 'available' ? this.#inventory.tools.length : undefined;
  }

  load = async (): Promise<void> => {
    if (this.#request) return;
    const request = new AbortController();
    this.#request = request;
    this.#inventory = { status: 'loading' };
    try {
      const inventory = await this.api.capabilities.get('sdk', this.connectorId, sdkSections, request.signal);
      if (request.signal.aborted) return;
      this.#inventory = inventory.tools_status === 'unavailable' ? { status: 'unavailable' } : { status: 'available', tools: inventory.tools };
      if (inventory.tools_status === 'available') this.onInventory(inventory);
    } catch (error) {
      if (!request.signal.aborted) {
        this.#inventory = { status: error instanceof HttpError && error.status === 404 ? 'missing' : 'failed' };
      }
    } finally {
      if (this.#request === request) this.#request = undefined;
    }
  };

  async refresh(): Promise<boolean> {
    this.dispose();
    await this.load();
    return this.inventory.status === 'available';
  }

  dispose = (): void => {
    this.#request?.abort();
    this.#request = undefined;
  };
}
