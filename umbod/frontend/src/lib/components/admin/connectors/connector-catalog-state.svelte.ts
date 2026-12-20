import type { ConnectorConfigurationPageData, ConnectorListItem } from '#lib/admin/connectors.js';
import { AuthenticationRequiredError } from '#lib/admin/infrastructure/transport.js';

type Mode = 'add' | 'configure';

type CatalogDependencies = {
  loadConfiguration: (id: string, signal: AbortSignal) => Promise<ConnectorConfigurationPageData>;
  clearFeedback: () => void;
};

export class ConnectorCatalogState {
  #mode = $state<Mode>();
  #selection = $state<string>();
  #pending = $state.raw<AbortController>();
  #configuration = $state.raw<Pick<ConnectorListItem, 'configurationFields' | 'configurationRevision'>>();

  constructor(private readonly dependencies: CatalogDependencies) {}

  get open(): boolean { return this.#mode !== undefined; }
  get mode(): Mode | undefined { return this.#mode; }
  get selectedConnectorId(): string | undefined { return this.#selection; }
  get loading(): boolean { return this.#pending !== undefined; }

  show = (): void => {
    this.clearSelection();
    this.#mode = 'add';
  };

  showConfigure = (id: string): Promise<void> => this.load('configure', id);

  select = async (connector: ConnectorListItem): Promise<void> => {
    const { id, configurationFields, configurationRevision } = connector;
    if (!configurationFields || !configurationRevision) return this.load('add', id);
    this.begin('add', id);
    this.#configuration = { configurationFields, configurationRevision };
  };

  private begin(mode: Mode, id: string): void {
    this.clearSelection();
    this.dependencies.clearFeedback();
    this.#mode = mode;
    this.#selection = id;
  }

  private async load(mode: Mode, id: string): Promise<void> {
    if (this.loading && this.#mode === mode && this.#selection === id) return;
    this.begin(mode, id);
    const controller = new AbortController();
    this.#pending = controller;
    try {
      const result = await this.dependencies.loadConfiguration(id, controller.signal);
      if (this.#pending !== controller) return;
      if (result.status === 'ready' && result.connector.id === id && result.connector.configurationRevision) {
        this.#configuration = { configurationFields: result.fields, configurationRevision: result.connector.configurationRevision };
      }
    } catch (error) {
      if (this.#pending === controller && !(error instanceof AuthenticationRequiredError)) throw error;
    } finally {
      if (this.#pending === controller) this.#pending = undefined;
    }
  }

  close = (): void => {
    this.clearSelection();
    this.#mode = undefined;
  };

  clearSelection = (): void => {
    this.#pending?.abort();
    this.#pending = undefined;
    this.#selection = undefined;
    this.#configuration = undefined;
  };

  navigating = (id: string | null): void => {
    if (this.open && (!id || id !== this.#selection)) this.close();
  };

  selectedConnector = (connectors: ConnectorListItem[]): ConnectorListItem | undefined => {
    if (!this.#configuration) return;
    const selected = connectors.find((connector) => connector.id === this.#selection);
    if (!selected || selected.isConfigured !== (this.#mode === 'configure')) return;
    return { ...selected, ...this.#configuration };
  };

  handleKeydown = (event: KeyboardEvent): void => {
    if (event.key === 'Escape' && this.open) this.close();
  };
}
