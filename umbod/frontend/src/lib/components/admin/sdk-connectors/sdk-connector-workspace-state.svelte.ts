import { resolve } from '$app/paths';
import type { ResolvedPathname } from '$app/types';
import type { SdkRevisionPin } from '#lib/admin/sdk-connectors/domain/revision.js';
import type { SdkConnectors } from '#lib/admin/sdk-connectors/port.js';
import { connectorWorkspaceHref, connectorWorkspaceRoutes, type SdkConnectorRow, type UnifiedConnectorInventory } from '#lib/admin/unified-connectors.js';
import { SdkToolsState } from './sdk-tools-state.svelte.js';
import { SdkConfigurationWizardState } from './sdk-configuration-wizard-state.svelte.js';
import { SdkConfigurationState } from './sdk-configuration-state.svelte.js';
import { SdkRuntimeState } from './sdk-runtime-state.svelte.js';
import { SdkRevisionState } from './sdk-revision-state.svelte.js';
import { targetEditors, type EditorStep } from './target-editors.js';

export type SdkConnectorWorkspaceData = UnifiedConnectorInventory & {
  connectors: readonly SdkConnectorRow[];
  selected: SdkConnectorRow | undefined;
  revisionPin?: SdkRevisionPin;
};

export class SdkConnectorConfigurationSelection {
  connectorId = $state<string>();

  open = (connectorId: string): void => { this.connectorId = connectorId; };
  close = (): void => { this.connectorId = undefined; };
}

type PublicationAction = NonNullable<SdkRuntimeState['publicationAction']>;
type PendingPublication = Readonly<{ connectorId: string; connectorName: string; action: PublicationAction }>;

export class SdkConnectorWorkspaceState {
  #actionMenuConnectorId = $state<string>();
  #pendingPublication = $state.raw<PendingPublication>();
  #pendingDeletion = $state<string>();
  #deletedId = $state<string>();
  readonly configuration: SdkConfigurationState | undefined;
  readonly configurationWizard: SdkConfigurationWizardState | undefined;
  readonly tools: SdkToolsState | undefined;
  readonly runtime: SdkRuntimeState | undefined;
  readonly revision: SdkRevisionState | undefined;
  readonly editors: readonly EditorStep[] = [];

  get actionMenuConnectorId(): string | undefined { return this.#actionMenuConnectorId; }
  get pendingPublication(): PendingPublication | undefined { return this.#pendingPublication; }
  get pendingDeletion(): string | undefined { return this.#pendingDeletion; }
  get canDelete(): boolean {
    return this.selectedId !== undefined && !this.runtime?.accessLost && !this.selectedRow?.installation && !this.#pendingDeletion && !this.#pendingPublication &&
      !this.configurationWizard?.saving && !this.#configurationBusy && !this.runtime?.writing && !this.revision?.busy;
  }
  get selectedId(): string | undefined {
    return this.configuration?.connector.id === this.#deletedId ? undefined : this.configuration?.connector.id;
  }

  get requestedCapability(): string | null {
    return new URL(this.readUrl()).searchParams.get('capability');
  }

  get selectedRow(): SdkConnectorRow | undefined {
    const row = this.configuration?.connector;
    const availability = this.revision?.availability;
    const installation = availability?.phase === 'current' ? availability.status.installation : undefined;
    if (!row) return undefined;
    return {
      ...row,
      installation: installation ?? row.installation,
      ready: this.runtime?.ready ?? row.ready,
      availableActions: this.runtime?.accessLost ? [] : row.availableActions
    };
  }

  get items(): readonly SdkConnectorRow[] {
    const selected = this.selectedRow;
    return this.data.connectors.filter((connector) => connector.id !== this.#deletedId)
      .map((connector) => selected?.id === connector.id ? selected : connector);
  }

  constructor(
    readonly data: SdkConnectorWorkspaceData,
    api: SdkConnectors,
    private readonly readUrl: () => string
  ) {
    if (!data.selected) return;
    const id = data.selected.id;
    this.configuration = new SdkConfigurationState(
      data.selected,
      api.configuration,
      () => this.runtime?.writing === true || this.revision?.busy === true || this.#pendingDeletion !== undefined,
      () => this.runtime?.supportsConfigurationCheck === true
    );
    const runtime = new SdkRuntimeState(
      id, api, this.configuration, () => this.configurationWizard?.saving === true || this.#configurationBusy || this.revision?.busy === true || this.#pendingDeletion !== undefined,
      () => this.revision?.invalidate(),
      () => { void this.revision?.reload(); }
    );
    this.runtime = runtime;
    this.tools = new SdkToolsState(id, api, (inventory) => runtime.reads.rebase(inventory), (name) => runtime.toolSettings.activationEnabled(name));
    this.revision = new SdkRevisionState(
      id, api,
      () => this.configurationWizard?.saving === true || this.#configurationBusy || runtime.writing || this.#pendingPublication !== undefined ||
        this.#pendingDeletion !== undefined,
      () => this.#refreshDetail(), data.revisionPin
    );
    this.editors = targetEditors(
      () => this.#configurationBusy || runtime.writing || this.revision?.busy === true || this.#pendingPublication !== undefined || this.#pendingDeletion !== undefined
    );
    this.configurationWizard = new SdkConfigurationWizardState(this.configuration, this.editors, async () => {
      const revision = this.revision;
      revision?.invalidate();
      const [runtimeCurrent] = await Promise.all([runtime.refresh(), revision?.reload()]);
      return runtimeCurrent && revision?.availability.phase === 'current';
    }, () => runtime.status === 'loading', api.bindingReviews);
  }

  get #configurationBusy(): boolean {
    return this.configuration?.checkStatus === 'checking' || this.configuration?.probeStatus === 'testing';
  }

  async #refreshDetail(): Promise<boolean> {
    this.configuration?.invalidate();
    for (const { editor } of this.editors) editor.close();
    const results = await Promise.allSettled([
      this.runtime?.refresh(), this.tools?.refresh()
    ]);
    return results.every((result) => result.status === 'fulfilled' && result.value === true);
  }

  setActionMenuOpen = (connectorId: string, open: boolean): void => {
    if (open) this.#actionMenuConnectorId = connectorId;
    else if (this.#actionMenuConnectorId === connectorId) this.closeActionMenu();
  };

  closeActionMenu = (): void => { this.#actionMenuConnectorId = undefined; };

  #publicationRuntimeFor(connectorId: string): SdkRuntimeState | undefined {
    if (connectorId !== this.selectedId) return undefined;
    return this.runtime;
  }

  requestPublication = (row: SdkConnectorRow, action: PublicationAction): void => {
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
      void runtime.changePublication().then((): void => this.configuration?.publicationChanged());
    }
    return pending.connectorId;
  };

  requestDeletion = (row: SdkConnectorRow): void => {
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
    const next = this.items[0] ?? this.data.unifiedRows.find((row) => row.kind !== 'sdk');
    return next ? connectorWorkspaceHref(next, this.requestedCapability) : resolve(connectorWorkspaceRoutes.sdk);
  };

  reloadRuntime = (): void => {
    void this.runtime?.refresh();
    void this.tools?.refresh();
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
