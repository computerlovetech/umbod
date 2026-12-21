import { goto } from '$app/navigation';
import { resolve } from '$app/paths';
import { SvelteMap } from 'svelte/reactivity';
import type { DownstreamMcpConnectorSummary } from '#lib/admin/downstream-mcp-connectors.js';
import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
import { AuthenticationRequiredError, HttpError, SchemaValidationError } from '#lib/admin/infrastructure/transport.js';
import { presentDownstreamMcpActionError } from '#lib/admin/downstream-mcp-errors.js';
import type { ConnectorPublication, PublicationAction } from '#lib/admin/connector-publication.js';
import type { AvailableInventory } from '#lib/admin/connector-inventory.js';

type MutationApi = {
  inventory: { listKind(kind: 'downstream_mcp'): Promise<AvailableInventory<'downstream_mcp'>> };
  publication: ConnectorPublication;
};

function refreshSelection(id?: string): Promise<void> {
  if (id) return goto(resolve(`admin/downstream-mcp-connectors?connector=${encodeURIComponent(id)}`), { refreshAll: true });
  return goto(resolve('admin/downstream-mcp-connectors'), { refreshAll: true });
}

export class DownstreamMcpMutationState {
  deletionId = $state<string | null>(null);
  deletionCompleted = $state(false);
  pending = $state<{ action: PublicationAction; id: string; name: string } | null>(null);
  readonly publicationStatuses = new SvelteMap<string, DownstreamMcpConnectorSummary['publication_status']>();
  private readonly publicationGenerations = new SvelteMap<string, number>();
  publicationGeneration = (id: string): number => this.publicationGenerations.get(id) ?? 0;
  private readonly personalValidation = new SvelteMap<string, boolean>();
  canPublish = (connector: DownstreamMcpConnectorSummary): boolean => connector.authorization_mode !== 'personal' || this.personalValidation.get(connector.connector_id) === true;
  setPersonalValidation = (id: string, validated: boolean): void => {
    if (this.disposed || this.authenticationLost) return;
    this.personalValidation.set(id, validated);
    if (!validated && this.pending?.action === 'publish' && this.pending.id === id) this.pending = null;
  };
  reconcilePublication = (id: string, status: DownstreamMcpConnectorSummary['publication_status']): void => {
    if (!this.disposed && !this.authenticationLost) this.publicationStatuses.set(id, status);
  };
  busy = $state(false);
  formLocked = $state(false);
  private setupLocked = $state(false);
  registrationLocked = $state(false);
  blocked = $state(false);
  authenticationLost = $state(false);
  message = $state('');
  private disposed = false;
  constructor(
    private readonly api: MutationApi = adminApi(),
    private readonly navigate: (id?: string) => Promise<void> = refreshSelection,
    private readonly reloadServers: () => void = () => window.location.assign(resolve('admin/downstream-mcp-connectors'))
  ) {}
  get locked(): boolean { return this.deletionId !== null || this.registrationLocked || this.formLocked || this.setupLocked || this.busy || this.blocked || this.authenticationLost || this.disposed; }
  setRegistrationLocked = (locked: boolean): void => { this.registrationLocked = locked; };
  setFormLocked = (locked: boolean): void => { this.formLocked = locked; };
  setSetupLocked = (locked: boolean): void => { this.setupLocked = locked; };
  requireReload = (message: string): void => { this.blocked = true; this.message = message; };
  requestDeletion = (id: string): void => {
    if (!this.locked && !this.pending) this.deletionId = id;
  };
  request = (action: PublicationAction, id: string, name: string): void => {
    if (!this.locked) this.pending = { action, id, name };
  };
  cancel = (): void => {
    if (this.busy) return;
    this.pending = null;
    this.deletionId = null;
  };
  loseAccess = (): void => {
    this.authenticationLost = true;
    this.deletionId = null;
    this.personalValidation.clear();
    this.publicationStatuses.clear();
    this.pending = null;
    this.message = 'Administration access was lost. Sign in again before reloading this page.';
  };
  reload = (): void => { if (!this.busy && !this.authenticationLost) this.reloadServers(); };
  refreshAfterDeletion = async (id: string): Promise<void> => {
    if (this.deletionId !== id || this.disposed || this.authenticationLost) return;
    this.deletionId = null;
    this.deletionCompleted = true;
    this.busy = true;
    this.blocked = true;
    this.message = '';
    try {
      const inventory = await this.api.inventory.listKind('downstream_mcp');
      if (this.disposed || this.authenticationLost) return;
      await this.navigate(inventory.connectors[0]?.connector_id);
    } catch (error) {
      if (this.disposed || this.authenticationLost) return;
      if (error instanceof AuthenticationRequiredError || error instanceof HttpError && [401, 403].includes(error.status)) this.loseAccess();
      else this.message = 'The connector was deleted, but the server list could not be refreshed. Reload servers to continue.';
    } finally { if (!this.disposed) this.busy = false; }
  };
  confirm = async (): Promise<void> => {
    if (this.locked || !this.pending) return;
    const { action, id } = this.pending;
    this.pending = null;
    this.busy = true;
    this.message = '';
    try {
      const publication = await this.api.publication.change('downstream_mcp', id, action);
      if (this.disposed || this.authenticationLost) return;
      this.publicationGenerations.set(publication.connector_id, this.publicationGeneration(publication.connector_id) + 1);
      this.reconcilePublication(publication.connector_id, publication.publication_status);
    } catch (error) {
      if (this.disposed) return;
      if (error instanceof AuthenticationRequiredError || error instanceof HttpError && [401, 403].includes(error.status)) this.loseAccess();
      else if (error instanceof HttpError && error.status >= 400 && error.status < 500 || error instanceof SchemaValidationError && error.direction === 'outbound') {
        this.message = error instanceof HttpError
          ? `${presentDownstreamMcpActionError(error, action === 'publish' ? 'Publication' : 'Unpublication').data.message} Reload authoritative state before trying again.`
          : 'The change was rejected. Reload authoritative state before trying again.';
        this.blocked = true;
      } else {
        this.blocked = true;
        this.message = 'The outcome is unknown. Reload authoritative server state before any further changes. Nothing will be replayed.';
      }
    } finally { if (!this.disposed) this.busy = false; }
  };
  dispose = (): void => { this.disposed = true; this.pending = null; this.deletionId = null; };
}
