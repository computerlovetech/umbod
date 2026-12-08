import { resolve } from '$app/paths';
import type { ResolvedPathname } from '$app/types';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { PortableConnectors } from '#lib/admin/portable-connectors/port.js';
import { connectorWorkspaceHref, connectorWorkspaceRoutes, portableRow, type PortableConnectorRow, type UnifiedConnectorInventory } from '#lib/admin/unified-connectors.js';
import { portableAccessFailure } from './portable-runtime-feedback.js';
import { PortableToolsState } from './portable-tools-state.svelte.js';
import { PortableConfigurationWizardState } from './portable-configuration-wizard-state.svelte.js';
import { PortableConfigurationState } from './portable-configuration-state.svelte.js';
import { PortableRuntimeState } from './portable-runtime-state.svelte.js';
import { PortableRevisionState } from './portable-revision-state.svelte.js';
import { PortableHttpAuthenticationState } from './portable-http-authentication-state.svelte.js';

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
  #pendingDeletion = $state.raw<PortableConnectorRow>();
  #deletionRequest = $state.raw<AbortController>();
  #deletionError = $state<string>();
  #deletedId = $state<string>();
  readonly configuration: PortableConfigurationState | undefined;
  readonly configurationWizard: PortableConfigurationWizardState | undefined;
  readonly tools: PortableToolsState | undefined;
  readonly runtime: PortableRuntimeState | undefined;
  readonly revision: PortableRevisionState | undefined;
  readonly httpAuthentication: PortableHttpAuthenticationState | undefined;

  get actionMenuConnectorId(): string | undefined { return this.#actionMenuConnectorId; }
  get pendingPublication(): PendingPublication | undefined { return this.#pendingPublication; }
  get pendingDeletion(): PortableConnectorRow | undefined { return this.#pendingDeletion; }
  get deleting(): boolean { return this.#deletionRequest !== undefined; }
  get deletionError(): string | undefined { return this.#deletionError; }
  get canDelete(): boolean {
    return this.selectedId !== undefined && !this.deleting && !this.#pendingPublication &&
      !this.configurationWizard?.saving && !this.#configurationBusy && !this.runtime?.writing && !this.revision?.busy && !this.httpAuthentication?.pending;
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
      id, api, () => this.configurationWizard?.saving === true || this.#configurationBusy || this.revision?.busy === true || this.#pendingDeletion !== undefined || this.httpAuthentication?.pending === true,
      () => this.revision?.invalidate(),
      () => { void this.revision?.reload(); }
    );
    this.runtime = runtime;
    this.configuration = new PortableConfigurationState(
      data.selected,
      api,
      () => runtime.writing || this.revision?.busy === true || this.#pendingDeletion !== undefined || this.httpAuthentication?.pending === true,
      () => runtime.requiresConfigurationCheck
    );
    this.tools = new PortableToolsState(id, api, (name) => runtime.toolSettings.activationEnabled(name));
    this.revision = new PortableRevisionState(
      id, api,
      () => this.configurationWizard?.saving === true || this.#configurationBusy || runtime.writing || this.#pendingPublication !== undefined ||
        this.#pendingDeletion !== undefined || this.httpAuthentication?.pending === true,
      (signal) => this.#refreshDetail(signal)
    );
    this.httpAuthentication = new PortableHttpAuthenticationState(
      id, api,
      () => this.#configurationBusy || runtime.writing || this.revision?.busy === true || this.#pendingPublication !== undefined || this.#pendingDeletion !== undefined,
      () => this.configurationWizard?.revisionChanged()
    );
    this.configurationWizard = new PortableConfigurationWizardState(this.configuration, this.httpAuthentication, async () => {
      const revision = this.revision;
      revision?.invalidate();
      const [runtimeCurrent] = await Promise.all([runtime.refresh(), revision?.reload()]);
      return runtimeCurrent && revision?.availability.phase === 'current';
    }, () => runtime.status === 'loading');
  }

  get #configurationBusy(): boolean {
    return this.configuration?.saveStatus === 'saving' || this.configuration?.checkStatus === 'checking';
  }

  async #refreshDetail(signal: AbortSignal): Promise<boolean> {
    this.configuration?.invalidate();
    void this.httpAuthentication?.load();
    const results = await Promise.allSettled([
      this.runtime?.refresh(), this.tools?.refresh(), this.#refreshSummary(signal)
    ]);
    return results.every((result) => result.status === 'fulfilled' && result.value === true);
  }

  async #refreshSummary(signal: AbortSignal): Promise<boolean> {
    const configuration = this.configuration;
    if (!configuration) return false;
    const { connectors } = await this.api.list(signal);
    const selected = connectors.find((connector) => connector.connector_id === configuration.connector.id);
    if (!selected || signal.aborted) return false;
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
    if (!this.canDelete || this.#pendingDeletion || row.id !== this.selectedId) return;
    this.#pendingDeletion = row;
    this.closeActionMenu();
  };

  cancelDeletion = (): string | undefined => {
    if (this.deleting) return undefined;
    const id = this.#pendingDeletion?.id;
    this.#pendingDeletion = undefined;
    this.#deletionError = undefined;
    return id;
  };

  confirmDeletion = async (): Promise<ResolvedPathname | undefined> => {
    const pending = this.#pendingDeletion;
    if (!pending || !this.canDelete) return undefined;
    const request = new AbortController();
    this.#deletionRequest = request;
    this.#deletionError = undefined;
    try {
      await this.api.delete(pending.id, request.signal);
    } catch (error) {
      if (request.signal.aborted) return undefined;
      if (!(error instanceof HttpError && error.status === 404)) {
        this.#deletionError = deletionFailureMessage(error);
        return undefined;
      }
    } finally {
      this.#deletionRequest = undefined;
    }
    if (request.signal.aborted) return undefined;
    this.cancelDeletion();
    this.httpAuthentication?.dispose();
    this.#deletedId = pending.id;
    const next = this.items[0] ?? this.data.unifiedRows.find((row) => row.kind !== 'portable');
    return next ? connectorWorkspaceHref(next, this.requestedCapability) : resolve(connectorWorkspaceRoutes.portable);
  };

  initialize = (): (() => void) => {
    void this.runtime?.load();
    void this.tools?.load();
    void this.revision?.reload();
    return this.dispose;
  };

  dispose = (): void => {
    this.cancelPublication();
    this.#deletionRequest?.abort();
    this.revision?.dispose();
    this.configuration?.dispose();
    this.runtime?.dispose();
    this.tools?.dispose();
    this.httpAuthentication?.dispose();
  };
}

function deletionFailureMessage(error: unknown): string {
  const accessFailure = portableAccessFailure(error);
  if (accessFailure === 'expired') return 'Sign in again to delete this connector.';
  if (accessFailure === 'denied') return 'You do not have permission to delete this connector.';
  if (error instanceof HttpError && error.status === 409) {
    return 'Remove this connector’s connector and tool grants in Permissions before deleting it.';
  }
  return 'Could not confirm deletion. Try again.';
}
