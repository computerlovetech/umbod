import { downstreamMcpProxySlugSchema, type DownstreamMcpConnector } from '#lib/admin/downstream-mcp-connectors.js';
import type { McpSetupDraft } from '../downstream-mcp-connectors/mcp-endpoint-setup-state.svelte.js';
import type { McpRegistration } from '../downstream-mcp-connectors/mcp-handoff.js';
import { suggestedConnectorId, suggestedToolNamePrefix } from '../shared/connector-name-suggestions';
import type { PersonalOverview, PersonalSaveResult } from '#lib/admin/personal-mcp-servers/domain/setup.js';
import type { PersonalServerAdministration } from '#lib/admin/personal-mcp-servers/administration.js';
import { createPersonalServerSchema, parseScopeText, type PersonalServerCreate, type PersonalSettings, type PersonalPolicy } from '#lib/admin/personal-mcp-servers/domain/schemas.js';
import { AuthenticationRequiredError, HttpError, SchemaValidationError } from '#lib/admin/infrastructure/transport.js';
import { PolicyForm } from './policy-form.svelte';
import type { InstanceConfigurationRoute } from '#lib/admin/instance-configuration-api.js';
import { personalServerAvailability, type PersonalServerAvailability } from '#lib/admin/personal-mcp-servers/domain/availability.js';

import type { AutomaticClient } from '#lib/admin/personal-mcp-servers/domain/discovery.js';
import type { PersonalServerDiscovery } from '#lib/admin/personal-mcp-servers/discovery-administration.js';
import { PersonalServerDiscoveryState } from './personal-server-discovery-state.svelte';

function accessDenied(error: unknown): boolean {
  return error instanceof AuthenticationRequiredError || error instanceof HttpError && (error.status === 401 || error.status === 403);
}

export type Confirmation = 'policy';
export class PersonalServerFormState {
  selected = $state.raw<DownstreamMcpConnector | null>(null);
  policy = $state.raw<PersonalPolicy | null>(null);
  loading = $state(false);
  busy = $state(false);
  blocked = $state(false);
  authenticationLost = $state(false);
  unavailable = $state(false);
  availability = $state.raw<PersonalServerAvailability>({ registration: 'unknown', authorization: 'unknown' });
  message = $state('');
  creating = $state(false);
  private pendingRegistration = $state<string | null>(null);
  get awaitingRegistration(): boolean { return this.pendingRegistration !== null; }
  confirmation = $state<Confirmation | null>(null);
  metadata = $state({ name: '', prefix: '', description: '', path: '', endpoint: '' });
  readonly discovery: PersonalServerDiscoveryState;
  readonly form = new PolicyForm((): void => { this.discovery.invalidateApproval(); this.confirmation = null; });
  private prefixEdited = false;
  private pathEdited = false;
  private epoch = 0;
  private disposed = false;
  constructor(private readonly api: PersonalServerAdministration, private readonly configuration: InstanceConfigurationRoute, private readonly targetId: string | null, discovery: PersonalServerDiscovery | null, private readonly completed: (result: PersonalOverview) => void | Promise<void> = () => {}, private readonly accessLost: () => void = () => {}, private readonly lockChanged: (locked: boolean) => void = () => {}, private readonly loaded: (result: PersonalOverview) => void = () => {}) { this.discovery = new PersonalServerDiscoveryState(discovery, (error) => { this.fail(error, false); this.lockChanged(this.locked); }, this.acceptAutomaticClient); }
  private acceptAutomaticClient = (client: AutomaticClient | null): void => {
    if (!this.savedAutomaticClient) this.form.setAutomaticProposal(client);
  };
  get savedAutomaticClient(): Exclude<AutomaticClient, { kind: 'unavailable' }> | null {
    const client = this.policy?.client;
    return client?.kind === 'dynamic_public' || client?.kind === 'dynamic_confidential' ? client : null;
  }
  get compatibleIssuer(): string {
    const result = this.discovery.result;
    if (!result || result.automatic_registration !== 'available' || result.endpoint_url !== this.metadata.endpoint) return '';
    const proposed = result.automatic_client;
    if (proposed.kind !== this.form.kind) return '';
    if (proposed.kind === 'dynamic_confidential' && proposed.token_endpoint_auth_method !== this.form.method) return '';
    return result.issuer_url;
  }
  rediscover = async (): Promise<void> => {
    if (this.locked || !this.policy || !this.form.automatic || this.discovery.pending) return;
    this.confirmation = null;
    this.discovery.reset(true);
    this.discovery.setEndpoint(this.metadata.endpoint);
    await this.discovery.retry();
  };
  get readyForPolicyReview(): boolean {
    if (this.locked || !this.selected || !this.policy) return false;
    if (!this.form.automatic) return true;
    if (!this.form.automaticResolved || this.discovery.pending || this.discovery.failed) return false;
    if (!this.discovery.attempted) return true;
    return !!this.compatibleIssuer && (!this.savedAutomaticClient || this.discovery.approved);
  }
  selectClient = async (value: string): Promise<void> => {
    if (this.locked || !this.selected || !this.policy) return;
    this.form.setKind(value);
    if (!this.form.automatic) {
      this.discovery.reset(false);
      return;
    }
    if (this.savedAutomaticClient) {
      this.form.setAutomaticProposal(this.savedAutomaticClient);
      this.form.set('issuer', this.savedAutomaticClient.approved_issuers?.[0] ?? '');
      return;
    }
    await this.rediscover();
  };
  get canSaveCreation(): boolean { return this.canRegister && this.discovery.canSave(this.form.kind); }
  get creationBlocker(): string {
    if (this.editing || !this.canRegister) return '';
    return this.discovery.creationBlocker(this.form.kind);
  }
  get editing(): boolean { return this.targetId !== null; }
  get canRegister(): boolean { return !this.targetId && !this.disposed && !this.locked && this.availability.registration === 'enabled'; }
  private async readAvailability(token: number): Promise<PersonalServerAvailability> {
    try { return personalServerAvailability(await this.configuration.get()); }
    catch (error) {
      if (this.current(token) && accessDenied(error)) this.fail(error, false);
      return { registration: 'unknown', authorization: 'unknown' };
    }
  }
  get locked(): boolean { return this.busy || this.loading || this.blocked || this.authenticationLost || this.unavailable; }
  private current(token: number): boolean { return !this.disposed && token === this.epoch; }
  private clear(): void {
    this.pendingRegistration = null;
    this.discovery.reset(false);
    this.availability = { registration: 'unknown', authorization: 'unknown' };
    this.selected = null;
    this.policy = null;
    this.creating = false;
    this.confirmation = null;
    this.resetMetadata();
    this.form.reset();
  }
  private fail(error: unknown, mutation: boolean): void {
    this.form.clearSecret();
    if (accessDenied(error)) {
      this.epoch++;
      this.clear();
      this.authenticationLost = true;
      this.accessLost();
      this.message = 'Administration access was lost. Sign in again before reloading this page.';
      return;
    }
    const code = error instanceof HttpError && typeof error.body === 'object' && error.body !== null && 'detail' in error.body && typeof error.body.detail === 'object' && error.body.detail !== null && 'code' in error.body.detail ? error.body.detail.code : null;
    if (error instanceof HttpError && error.status === 404) {
      this.unavailable = code === 'personal_connections_unavailable' || this.creating;
      this.blocked = true;
      if (code === 'personal_connections_unavailable') {
        this.availability = { registration: 'disabled', authorization: 'unknown' };
        this.message = 'Personal connections are unavailable in this deployment. An operator must enable personal connections and configure a stable identity namespace. Startup settings cannot be edited here. Reload after the deployment is configured.';
      } else {
        this.availability = { registration: 'unknown', authorization: 'unknown' };
        this.message = 'This server or its personal OAuth policy is unavailable. Reload to reconcile the inventory and check registration availability.';
      }
    } else if (error instanceof HttpError && error.status === 409) {
      this.blocked = true;
      this.message = 'OAuth settings changed elsewhere. Reload authoritative settings before saving again. Your change was not replayed.';
    } else if (mutation && !(error instanceof HttpError && error.status >= 400 && error.status < 500) && !(error instanceof SchemaValidationError && error.direction === 'outbound')) {
      this.blocked = true;
      this.message = 'The outcome is unknown. Reload authoritative server state before any further changes. Nothing will be replayed.';
    } else {
      this.message = mutation ? 'The change was rejected. Check the values and permissions before trying again; confidential saves require a fresh secret.' : 'Personal MCP servers could not be loaded. Reload to try again.';
    }
  }
  reload = async (): Promise<void> => {
    if (this.busy || this.disposed || this.authenticationLost) return;
    if (this.pendingRegistration) {
      if (!this.loading) await this.refreshRegistration(this.pendingRegistration, ++this.epoch);
      return;
    }
    if (!this.targetId && this.blocked) return;
    const token = ++this.epoch;
    this.loading = true;
    if (this.editing) this.lockChanged(true);
    this.discovery.reset(false);
    this.form.reset();
    this.confirmation = null;
    this.selected = null;
    this.policy = null;
    try {
      if (this.targetId) {
        const result = await this.api.get(this.targetId);
        if (!this.current(token)) return;
        this.apply(result);
        this.loaded(result);
      } else {
        const availability = await this.readAvailability(token);
        if (!this.current(token)) return;
        this.availability = availability;
      }
      this.blocked = false;
      this.unavailable = false;
      this.message = '';
    } catch (error) { if (this.current(token)) { this.blocked = true; this.fail(error, false); } }
    finally { if (this.current(token) || this.authenticationLost) { this.loading = false; this.lockChanged(this.locked); } }
  };
  private apply({ connector, policy }: PersonalOverview): void {
    if (connector.connector_id !== this.targetId || policy.connector_id !== this.targetId) throw new SchemaValidationError('inbound', []);
    this.selected = connector;
    this.policy = policy;
    this.metadata = { name: connector.display_name, prefix: connector.tool_name_prefix, description: connector.capability_description, path: connector.public_path.replace(/^\/mcp\/proxies\//, ''), endpoint: connector.endpoint_url };
    this.form.reset(policy);
  }
  #handoff?: McpRegistration;

  openCreate = (draft?: McpSetupDraft): void => {
    if (!this.canRegister) return;
    this.form.reset();
    this.resetMetadata();
    this.discovery.reset(true);
    this.#handoff = draft?.handoff;
    if (draft) {
      this.setMetadata('name', draft.displayName);
      this.setMetadata('description', draft.description);
      this.setMetadata('endpoint', draft.endpointUrl);
      if (draft.handoff?.toolNamePrefix) this.setMetadata('prefix', draft.handoff.toolNamePrefix);
      if (draft.handoff?.pathSuffix) this.setMetadata('path', draft.handoff.pathSuffix);
    }
    this.creating = true;
    this.message = '';
  };
  close = (): void => {
    if (this.busy) return;
    this.creating = false;
    this.discovery.reset(false);
    this.confirmation = null;
    this.form.reset(this.policy ?? undefined);
  };
  handleNativeInvalid = (): void => {
    this.form.clearSecret();
    this.message = 'Complete all required fields before continuing. The client secret was cleared; enter a fresh secret before submitting again.';
  };
  private resetMetadata(): void {
    this.metadata = { name: '', prefix: '', description: '', path: '', endpoint: '' };
    this.prefixEdited = false;
    this.pathEdited = false;
  }
  setMetadata = (field: keyof PersonalServerFormState['metadata'], value: string): void => {
    if (this.editing || this.locked || this.disposed) return;
    this.metadata[field] = value;
    if (field === 'endpoint') this.discovery.setEndpoint(value);
    if (field === 'prefix') this.prefixEdited = true;
    if (field === 'path') this.pathEdited = true;
    if (field !== 'name') return;
    if (!this.prefixEdited) this.metadata.prefix = value.trim() ? suggestedToolNamePrefix(value) : '';
    if (!this.pathEdited) {
      const slug = suggestedConnectorId(value).slice(0, 63);
      this.metadata.path = !slug || downstreamMcpProxySlugSchema.safeParse(slug).success ? slug : `${slug}-server`;
    }
  };
  requestConfirmation = (action: Confirmation): void => {
    if (!this.readyForPolicyReview) return;
    this.confirmation = action;
  };
  create = async (): Promise<void> => {
    if (!this.canSaveCreation || !this.creating) { this.form.clearSecret(); return; }
    let input: PersonalServerCreate;
    try {
      input = createPersonalServerSchema.parse({ metadata: { display_name: this.metadata.name, tool_name_prefix: this.metadata.prefix, capability_description: this.metadata.description, public_path: `/mcp/proxies/${this.metadata.path}` }, configuration: { endpoint_url: this.metadata.endpoint, oauth_configuration: this.form.settings(this.discovery.proposal) } });
    } catch {
      this.form.clearSecret();
      this.message = 'Check all server and OAuth settings. Scopes must be unique ASCII tokens separated by ordinary spaces; confidential writes require a fresh secret.';
      return;
    }
    this.form.clearSecret();
    await this.mutate(async () => {
      const handoff = this.#handoff;
      if (handoff && (!await handoff.current() || this.disposed)) return null;
      return handoff ? this.api.create(input, handoff.id) : this.api.create(input);
    });
  };
  confirm = async (): Promise<void> => {
    if (!this.readyForPolicyReview || !this.confirmation || !this.selected || !this.policy) return;
    const id = this.selected.connector_id;
    const revision = this.policy.revision;
    this.confirmation = null;
    let settings: PersonalSettings;
    try {
      const issuer = this.form.automatic && this.compatibleIssuer;
      settings = this.form.settings(issuer ? { issuer, scopes: parseScopeText(this.form.scopes) } : undefined);
    }
    catch {
      this.form.clearSecret();
      this.message = 'Check OAuth settings. Scopes must be unique ASCII tokens separated by ordinary spaces; confidential writes require a fresh secret.';
      return;
    }
    this.form.clearSecret();
    await this.mutate(() => this.api.replacePolicy(id, { expected_revision: revision, settings }));
  };
  private async refreshRegistration(id: string, token: number): Promise<void> {
    this.pendingRegistration = id;
    this.message = 'Settings saved. Loading the current configuration…';
    this.loading = true;
    try {
      const overview = await this.api.get(id);
      if (!this.current(token)) return;
      if (overview.connector.connector_id !== id || overview.policy.connector_id !== id) throw new SchemaValidationError('inbound', []);
      this.pendingRegistration = null;
      this.creating = false;
      await this.completed(overview);
      if (!this.current(token)) return;
      this.blocked = false;
      this.unavailable = false;
      this.message = '';
    } catch (error) {
      if (!this.current(token)) return;
      this.savedButUnavailable(error);
    } finally {
      if (this.current(token) || this.authenticationLost) {
        this.loading = false;
        if (!this.busy) this.lockChanged(this.locked);
      }
    }
  }
  private savedButUnavailable(error: unknown): void {
    if (accessDenied(error)) return this.fail(error, false);
    this.blocked = true;
    this.message = 'Settings saved. Reload to see the current configuration before making further changes.';
  }
  private async mutate(operation: () => Promise<PersonalSaveResult | null>): Promise<void> {
    const token = ++this.epoch;
    this.busy = true;
    this.lockChanged(true);
    this.message = '';
    let committed = false;
    try {
      const result = await operation();
      if (!this.current(token)) return;
      this.discovery.reset(false);
      this.form.reset();
      this.#handoff = undefined;
      if (!this.editing && result?.outcome === 'refresh_required') {
        await this.refreshRegistration(result.connector_id, token);
        return;
      }
      this.creating = false;
      if (!result) return;
      committed = true;
      const overview = result.outcome === 'refresh_required' ? await this.api.get(result.connector_id) : result;
      if (!this.current(token)) return;
      if (this.targetId) this.apply(overview);
      await this.completed(overview);
    } catch (error) {
      if (!this.current(token)) return;
      if (committed) this.savedButUnavailable(error);
      else this.fail(error, true);
    } finally {
      if (this.current(token) || this.authenticationLost) {
        this.busy = false;
        this.lockChanged(this.locked);
      }
    }
  }
  dispose = (): void => {
    this.disposed = true;
    this.epoch++;
    this.clear();
    this.lockChanged(false);
  };
}
