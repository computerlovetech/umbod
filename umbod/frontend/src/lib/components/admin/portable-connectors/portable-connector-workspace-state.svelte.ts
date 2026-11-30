import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import type { PortableConnectorRow, UnifiedConnectorInventory } from '#lib/admin/unified-connectors.js';
import { PortableToolsState } from './portable-tools-state.svelte.js';
import { PortableConfigurationState } from './portable-configuration-state.svelte.js';
import { PortableRuntimeState } from './portable-runtime-state.svelte.js';

export type PortableConnectorWorkspaceData = UnifiedConnectorInventory & {
  connectors: readonly PortableConnectorRow[];
  selected: PortableConnectorRow | undefined;
};

export class PortableConnectorConfigurationSelection {
  connectorId = $state<string>();

  open = (connectorId: string): void => { this.connectorId = connectorId; };
  close = (): void => { this.connectorId = undefined; };
}

type PublicationAction = NonNullable<PortableRuntimeState['publicationAction']>;
type PendingPublication = Readonly<{ connectorId: string; connectorName: string; action: PublicationAction }>;

export class PortableConnectorWorkspaceState {
  #actionMenuConnectorId = $state<string>();
  #pendingPublication = $state.raw<PendingPublication>();
  readonly configuration: PortableConfigurationState | undefined;
  readonly tools: PortableToolsState | undefined;
  readonly runtime: PortableRuntimeState | undefined;

  get actionMenuConnectorId(): string | undefined { return this.#actionMenuConnectorId; }
  get pendingPublication(): PendingPublication | undefined { return this.#pendingPublication; }

  get requestedCapability(): string | null {
    return new URL(this.readUrl()).searchParams.get('capability');
  }

  get items(): readonly PortableConnectorRow[] {
    const selected = this.configuration?.connector;
    return this.data.connectors.map((connector) => selected?.id === connector.id ? selected : connector);
  }

  constructor(readonly data: PortableConnectorWorkspaceData, api: PortableConnectors, private readonly readUrl: () => string) {
    if (!data.selected) return;
    const runtime = new PortableRuntimeState(data.selected.id, api, () => this.configuration?.saveStatus === 'saving');
    this.runtime = runtime;
    this.configuration = new PortableConfigurationState(
      data.selected,
      api,
      () => runtime.writing,
      () => { void runtime.load(); },
      () => runtime.supportsConfigurationCheck
    );
    this.tools = new PortableToolsState(data.selected.id, api, (name) => runtime.toolSettings.activationEnabled(name));
  }

  setActionMenuOpen = (connectorId: string, open: boolean): void => {
    if (open) this.#actionMenuConnectorId = connectorId;
    else if (this.#actionMenuConnectorId === connectorId) this.closeActionMenu();
  };

  closeActionMenu = (): void => { this.#actionMenuConnectorId = undefined; };

  publicationRuntimeFor(connectorId: string): PortableRuntimeState | undefined {
    if (connectorId !== this.data.selected?.id || connectorId !== this.configuration?.connector.id) return undefined;
    return this.runtime;
  }

  requestPublication = (row: PortableConnectorRow, action: PublicationAction): void => {
    const runtime = this.publicationRuntimeFor(row.id);
    if (this.#pendingPublication || !runtime || runtime.controlsDisabled || runtime.publicationAction !== action) return;
    this.#pendingPublication = { connectorId: row.id, connectorName: row.name, action };
    this.closeActionMenu();
  };

  cancelPublication = (): string | undefined => {
    const connectorId = this.#pendingPublication?.connectorId;
    this.#pendingPublication = undefined;
    return connectorId;
  };

  confirmPublication = (): string | undefined => {
    const pending = this.#pendingPublication;
    if (!pending) return undefined;
    this.cancelPublication();
    const runtime = this.publicationRuntimeFor(pending.connectorId);
    if (runtime && !runtime.controlsDisabled && runtime.publicationAction === pending.action) {
      void runtime.changePublication();
    }
    return pending.connectorId;
  };

  initialize = (): (() => void) => {
    void this.runtime?.load();
    void this.tools?.load();
    return this.dispose;
  };

  dispose = (): void => {
    this.cancelPublication();
    this.configuration?.dispose();
    this.runtime?.dispose();
    this.tools?.dispose();
  };
}
