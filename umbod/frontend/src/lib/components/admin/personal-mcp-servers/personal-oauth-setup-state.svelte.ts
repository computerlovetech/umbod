import type { PersonalServerAdministration } from '#lib/admin/personal-mcp-servers/administration.js';
import type { PersonalPolicy } from '#lib/admin/personal-mcp-servers/domain/schemas.js';
import type { PersonalOverview, SetupDiscovery, SetupStatus } from '#lib/admin/personal-mcp-servers/domain/setup.js';
import type { DownstreamMcpConnector } from '#lib/admin/downstream-mcp-connectors.js';
import { AuthenticationRequiredError, HttpError, SchemaValidationError } from '#lib/admin/infrastructure/transport.js';

type SetupSnapshot<T> = T extends readonly unknown[] ? ReadonlyArray<SetupSnapshot<T[number]>> : T extends object ? { readonly [Key in keyof T]: SetupSnapshot<T[Key]> } : T;

const compatibilityGuidance: Record<Extract<SetupStatus['state'], { status: 'failed' }>['reason'], string> = {
  resource_mismatch: 'The MCP endpoint must exactly match the server’s resource URL, including its path and trailing slash (/). Check whether a final / is required in Edit, then check again.',
  issuer_mismatch: 'The authorization provider does not match. Choose the correct provider in Edit.',
  ambiguous_issuer: 'The server lists multiple providers. Select an authorization provider in Edit.',
  pkce_s256_required: 'This provider does not support secure sign-in. Ask its administrator to update the server.',
  authorization_code_required: 'This provider does not support secure sign-in. Ask its administrator to update the server.',
  code_response_required: 'This provider does not support secure sign-in. Ask its administrator to update the server.',
  client_auth_required: 'The client authentication method is unsupported. Fix the OAuth application settings.',
  registration_unavailable: 'Automatic registration is unavailable. Use an existing client in Edit.',
  registration_contract_mismatch: 'The provider returned unsupported client settings. Review the configuration in Edit.',
  provider_rejected: 'The provider rejected this configuration. Review the settings in Edit.',
  invalid_response: 'The provider returned an unsupported response. Review the configuration in Edit.',
  unsupported: 'The provider does not support this configuration. Review the settings in Edit.',
  scope_mismatch: 'The provider returned different permissions. Review the requested permissions in settings.',
  timeout: 'The provider did not respond in time. Check its availability before checking again.',
  network_failure: 'The provider could not be reached. Check its availability before checking again.',
  unexpected_failure: 'The check could not complete. Check the provider before checking again.'
};

export class PersonalOAuthSetupState {
  private overview = $state.raw<PersonalOverview | null>(null);
  private pendingOperation = $state<'loading' | 'check' | null>(null);
  private feedback = $state('');
  private blocked = $state(false);
  private denied = $state(false);
  private id: string | null = null;
  private epoch = 0;
  private disposed = false;
  constructor(
    private readonly servers: Pick<PersonalServerAdministration, 'get' | 'check'>,
    private readonly validationChanged: (id: string, validated: boolean) => void,
    private readonly publicationChanged: (id: string, status: DownstreamMcpConnector['publication_status']) => void,
    private readonly accessLost: () => void,
    private readonly mutationLockChanged: (locked: boolean) => void,
    private readonly available: () => boolean = () => true,
    private readonly publicationGeneration: (id: string) => number = () => 0
  ) {}
  private get currentStatus(): SetupStatus | null { return this.overview?.setup ?? null; }
  private get currentPolicy(): PersonalPolicy | null { return this.overview?.policy ?? null; }
  get status(): SetupSnapshot<SetupStatus> | null { return this.currentStatus; }
  get policy(): SetupSnapshot<PersonalPolicy> | null { return this.currentPolicy; }
  get pending(): string | null { return this.pendingOperation; }
  get message(): string { return this.feedback; }
  get accessDenied(): boolean { return this.denied; }
  get requiresRefresh(): boolean { return this.blocked || this.overview?.outcome === 'in_progress'; }
  get locked(): boolean { return this.disposed || this.denied || this.requiresRefresh || this.pendingOperation !== null || !this.available(); }
  get canCheck(): boolean { return !this.locked && this.currentStatus !== null; }
  sidebarLabel(connectorId: string): string {
    if (this.id !== connectorId || this.disposed) return 'Check unavailable';
    switch (this.outcome) {
      case 'loading': return 'Loading check';
      case 'in_progress':
      case 'checking': return 'Checking configuration';
      case 'ready': return 'Configuration ready';
      case 'changes_required': return 'Changes required';
      case 'failed': return 'Check failed';
      case 'required': return 'Check required';
      default: return 'Check unavailable';
    }
  }
  get validated(): boolean { return this.outcome === 'ready'; }
  get discovery(): SetupSnapshot<SetupDiscovery> | null {
    const state = this.currentStatus?.state;
    return state?.status === 'discovered' ? state.discovery : state?.status === 'validated' || state?.status === 'scope_mismatch' ? state.result.discovery : null;
  }
  get returnedScopes(): readonly string[] | null {
    return this.currentStatus?.state.status === 'scope_mismatch' ? this.currentStatus.state.result.returned_scopes : null;
  }
  get editProposal(): { issuer: string; scopes: readonly string[] } | undefined {
    const state = this.currentStatus?.state;
    if (!this.currentPolicy || !(state?.status === 'discovered' || state?.status === 'scope_mismatch')) return undefined;
    const discovery = state.status === 'discovered' ? state.discovery : state.result.discovery;
    return { issuer: discovery.issuer_url, scopes: this.currentPolicy.requested_scopes };
  }
  get outcome(): PersonalOverview['outcome'] | 'loading' | 'checking' | 'unknown' | 'denied' {
    if (this.denied) return 'denied';
    if (this.pendingOperation === 'loading') return 'loading';
    if (this.pendingOperation === 'check') return 'checking';
    return this.overview?.outcome ?? 'unknown';
  }
  private current(token: number): boolean { return !this.disposed && !this.denied && this.epoch === token; }
  private invalidate(): void {
    if (this.id) this.validationChanged(this.id, false);
    this.overview = null;
  }
  private accept(result: PersonalOverview, generation: number): void {
    const { connector, policy, setup, outcome } = result;
    if (connector.connector_id !== this.id || policy.connector_id !== this.id || setup && (setup.connector_id !== this.id || setup.policy_revision !== policy.revision)) throw new SchemaValidationError('inbound', []);
    this.overview = result;
    if (generation === this.publicationGeneration(connector.connector_id)) this.publicationChanged(connector.connector_id, connector.publication_status);
    this.validationChanged(connector.connector_id, outcome === 'ready');
    this.blocked = false;
    this.feedback = '';
    const state = setup?.state;
    if (state?.status === 'failed') this.feedback = compatibilityGuidance[state.reason];
    if (state?.status === 'scope_mismatch') this.feedback = compatibilityGuidance.scope_mismatch;
    if (state?.status === 'discovered') this.feedback = 'Review the authorization provider in settings.';
    if (outcome === 'unavailable') this.feedback = 'OAuth is disabled in this deployment.';
  }
  attach = (id: string): void => {
    if (this.id !== id) void this.load(id);
  };
  reconcile = (result: PersonalOverview, generation = this.publicationGeneration(result.connector.connector_id)): void => {
    if (this.disposed || this.denied || this.id && this.id !== result.connector.connector_id) return;
    this.epoch++;
    this.finish();
    this.id = result.connector.connector_id;
    this.accept(result, generation);
  };
  load = async (id: string): Promise<void> => {
    if (this.disposed || this.denied || this.pendingOperation && id === this.id) return;
    if (this.id !== id) this.detach();
    this.id = id;
    await this.run('loading', id, () => this.servers.get(id));
  };
  refresh = async (): Promise<void> => { if (this.id) await this.load(this.id); };
  check = async (): Promise<void> => {
    if (!this.canCheck || !this.currentStatus) return;
    const { connector_id, revision } = this.currentStatus;
    await this.run('check', connector_id, () => this.servers.check(connector_id, { expected_revision: revision }));
  };
  private async run(operation: 'loading' | 'check', id: string, request: () => Promise<PersonalOverview>): Promise<void> {
    const token = ++this.epoch;
    const generation = this.publicationGeneration(id);
    this.invalidate();
    this.pendingOperation = operation;
    if (operation === 'check') this.mutationLockChanged(true);
    this.feedback = '';
    try {
      const result = await request();
      if (this.current(token)) this.accept(result, generation);
    } catch (error) { if (this.current(token)) this.fail(error, operation === 'check'); }
    finally { if (this.current(token)) this.finish(); }
  }
  private fail(error: unknown, mutation: boolean): void {
    this.invalidate();
    if (error instanceof AuthenticationRequiredError || error instanceof HttpError && [401, 403].includes(error.status)) {
      this.denied = true;
      this.epoch++;
      this.finish();
      this.accessLost();
      this.feedback = 'Administration access was lost. Sign in again before reloading this page.';
      return;
    }
    this.blocked = true;
    this.feedback = mutation && !(error instanceof HttpError && error.status >= 400 && error.status < 500) && !(error instanceof SchemaValidationError && error.direction === 'outbound')
      ? 'The check may have completed. Refresh status before starting another.'
      : error instanceof HttpError && error.status === 409
        ? 'Settings changed elsewhere. Refresh status before continuing.'
        : 'The configuration could not be checked. Refresh status before continuing.';
  }
  private finish(): void {
    const operation = this.pendingOperation;
    this.pendingOperation = null;
    if (operation === 'check') this.mutationLockChanged(false);
  }
  detach = (): void => {
    this.epoch++;
    this.invalidate();
    this.blocked = false;
    this.feedback = '';
    this.id = null;
    this.finish();
  };
  dispose = (): void => { this.detach(); this.disposed = true; };
}
