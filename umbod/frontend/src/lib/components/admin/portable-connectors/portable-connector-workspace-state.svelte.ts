import { resolve } from '$app/paths';
import type { ResolvedPathname } from '$app/types';
import type { PortableRevisionPin } from '#lib/admin/portable-connectors/domain/revision.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { connectorWorkspaceHref, connectorWorkspaceRoutes, portableRow, type PortableConnectorRow, type UnifiedConnectorInventory } from '#lib/admin/unified-connectors.js';
import { PortableToolsState } from './portable-tools-state.svelte.js';
import { PortableConfigurationWizardState } from './portable-configuration-wizard-state.svelte.js';
import { PortableConfigurationState } from './portable-configuration-state.svelte.js';
import { PortableRuntimeState } from './portable-runtime-state.svelte.js';
import { PortableRevisionState } from './portable-revision-state.svelte.js';
import { targetEditors, type EditorStep } from './target-editors.js';

export type PortableConnectorWorkspaceData = UnifiedConnectorInventory & {
  connectors: readonly PortableConnectorRow[];
  selected: PortableConnectorRow | undefined;
  revisionPin?: PortableRevisionPin;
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
  #pendingDeletion = $state<string>();
  #deletedId = $state<string>();
  readonly configuration: PortableConfigurationState | undefined;
  readonly configurationWizard: PortableConfigurationWizardState | undefined;
  readonly tools: PortableToolsState | undefined;
  readonly runtime: PortableRuntimeState | undefined;
  readonly revision: PortableRevisionState | undefined;
  readonly editors: readonly EditorStep[] = [];

  get actionMenuConnectorId(): string | undefined { return this.#actionMenuConnectorId; }
  get pendingPublication(): PendingPublication | undefined { return this.#pendingPublication; }
  get pendingDeletion(): string | undefined { return this.#pendingDeletion; }
  get canDelete(): boolean {
    return this.selectedId !== undefined && !this.#pendingDeletion && !this.#pendingPublication &&
      !this.configurationWizard?.saving && !this.#configurationBusy && !this.runtime?.writing && !this.revision?.busy;
  }
  get selectedId(): string | undefined {
    return this.configuration?.connector.id === this.#deletedId ? undefined : this.configuration?.connector.id;
  }

  get requestedCapability(): string | null {
    return new URL(this.readUrl()).searchParams.get('capability');
  }

  get items(): readonly PortableConnectorRow[] {
    const selected = this.configuration?.connector;
    return this.data.connectors.filter((connector) => connector.id !== this.#deletedId)
      .map((connector) => selected?.id === connector.id ? selected : connector);
  }

  constructor(
    readonly data: PortableConnectorWorkspaceData,
    private readonly api: PortableConnectors,
    private readonly readUrl: () => string
  ) {
    if (!data.selected) return;
    const id = data.selected.id;
    const runtime = new PortableRuntimeState(
      id, api, () => this.configurationWizard?.saving === true || this.#configurationBusy || this.revision?.busy === true || this.#pendingDeletion !== undefined,
      () => this.revision?.invalidate(),
      () => { void this.revision?.reload(); }
    );
    this.runtime = runtime;
    this.configuration = new PortableConfigurationState(
      data.selected,
      api.configuration,
      () => runtime.writing || this.revision?.busy === true || this.#pendingDeletion !== undefined,
      () => runtime.supportsConfigurationCheck
    );
    this.tools = new PortableToolsState(id, api, (name) => runtime.toolSettings.activationEnabled(name));
    this.revision = new PortableRevisionState(
      id, api,
      () => this.configurationWizard?.saving === true || this.#configurationBusy || runtime.writing || this.#pendingPublication !== undefined ||
        this.#pendingDeletion !== undefined,
      (signal) => this.#refreshDetail(signal), data.revisionPin
    );
    this.editors = targetEditors(
      () => this.#configurationBusy || runtime.writing || this.revision?.busy === true || this.#pendingPublication !== undefined || this.#pendingDeletion !== undefined
    );
    this.configurationWizard = new PortableConfigurationWizardState(this.configuration, this.editors, async () => {
      const revision = this.revision;
      revision?.invalidate();
      const [runtimeCurrent] = await Promise.all([runtime.refresh(), revision?.reload()]);
      return runtimeCurrent && revision?.availability.phase === 'current';
    }, () => runtime.status === 'loading', api.bindingReviews);
  }

  get #configurationBusy(): boolean {
    return this.configuration?.saveStatus === 'saving' || this.configuration?.checkStatus === 'checking';
  }

  async #refreshDetail(signal: AbortSignal): Promise<boolean> {
    this.configuration?.invalidate();
    for (const { editor } of this.editors) editor.close();
    const results = await Promise.allSettled([
      this.runtime?.refresh(), this.tools?.refresh(), this.#refreshSummary(signal)
    ]);
    return results.every((result) => result.status === 'fulfilled' && result.value === true);
  }

  async #refreshSummary(signal: AbortSignal): Promise<boolean> {
    const configuration = this.configuration;
    if (!configuration) return false;
    const selected = await this.api.inventory.get('portable', configuration.connector.id, signal);
    if (signal.aborted) return false;
    configuration.updateConnector(portableRow(selected));
    return true;
  }

  setActionMenuOpen = (connectorId: string, open: boolean): void => {
    if (open) this.#actionMenuConnectorId = connectorId;
    else if (this.#actionMenuConnectorId === connectorId) this.closeActionMenu();
  };

  closeActionMenu = (): void => { this.#actionMenuConnectorId = undefined; };

  #publicationRuntimeFor(connectorId: string): PortableRuntimeState | undefined {
    if (connectorId !== this.selectedId) return undefined;
    return this.runtime;
  }

  requestPublication = (row: PortableConnectorRow, action: PublicationAction): void => {
    const runtime = this.#publicationRuntimeFor(row.id);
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
    const runtime = this.#publicationRuntimeFor(pending.connectorId);
    if (runtime && !runtime.controlsDisabled && runtime.publicationAction === pending.action) {
      void runtime.changePublication();
    }
    return pending.connectorId;
  };

  requestDeletion = (row: PortableConnectorRow): void => {
    if (!this.canDelete || row.id !== this.selectedId) return;
    this.#pendingDeletion = row.id;
    this.closeActionMenu();
  };

  closeDeletion = (): string | undefined => {
    const id = this.#pendingDeletion;
    this.#pendingDeletion = undefined;
    return id;
  };

  completeDeletion = (): ResolvedPathname | undefined => {
    const id = this.closeDeletion();
    if (!id || id !== this.selectedId) return undefined;
    for (const { editor } of this.editors) editor.close();
    this.#deletedId = id;
    const next = this.items[0] ?? this.data.unifiedRows.find((row) => row.kind !== 'portable');
    return next ? connectorWorkspaceHref(next, this.requestedCapability) : resolve(connectorWorkspaceRoutes.portable);
  };

  initialize = (): (() => void) => {
    void this.runtime?.load();
    void this.tools?.load();
    void this.revision?.initialize();
    return this.dispose;
  };

  dispose = (): void => {
    this.cancelPublication();
    this.closeDeletion();
    this.revision?.dispose();
    this.configuration?.dispose();
    this.runtime?.dispose();
    this.tools?.dispose();
    for (const { editor } of this.editors) editor.close();
  };
}
