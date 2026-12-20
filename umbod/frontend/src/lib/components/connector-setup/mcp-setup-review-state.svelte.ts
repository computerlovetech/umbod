import { connectionRejection } from '#lib/admin/downstream-mcp-errors.js';
import { downstreamMcpHeaderTypeSchema } from '#lib/admin/downstream-mcp-connectors.js';
import { mcpCorrectionSchema, type McpCorrection, mcpApprovalSchema, type McpApproval, type McpConfiguration, type McpSetup, type McpSetupReview } from '#lib/admin/mcp-setup.js';
import { McpHandoff } from '../admin/downstream-mcp-connectors/mcp-handoff.js';

export class McpSetupReviewState {
  review = $state.raw<Extract<McpSetupReview, { status: 'needs_attention' }>>();
  proposal = $state.raw<McpConfiguration>();
  draft = $state.raw<McpCorrection>();
  confirmed = $state(false);
  failed = $state(false);
  busy = $state(false);
  error = $state('');
  readonly #handoff: McpHandoff;
  readonly #controller = new AbortController();

  constructor(
    private readonly id: string,
    private readonly api: McpSetup,
    private readonly openConnector: (id: string) => void,
    private readonly configure: (id: string) => Promise<void>
  ) {
    this.#handoff = new McpHandoff(api, (outcome) => {
      this.proposal = undefined;
      if (outcome.status === 'registered') openConnector(outcome.connector_id);
      else if (outcome.status === 'failed') this.failed = true;
      else this.review = outcome;
    });
  }

  get endpointLocked(): boolean {
    return this.settings?.credential_action === 'preserve' && this.settings.authentication.auth_type !== 'none';
  }

  get settings(): McpCorrection | undefined {
    return this.draft ?? this.proposal;
  }

  get requiresConsent(): boolean {
    return !!this.proposal?.credential_configured && this.proposal.credential_action !== 'preserve';
  }

  confirm = (checked: boolean): void => {
    this.confirmed = checked && !this.draft && !this.busy;
  };

  private edit(authentication: McpCorrection['authentication'], credential_action: McpCorrection['credential_action'], endpoint_url: string): void {
    if (!this.proposal || this.busy) return;
    this.confirmed = false;
    this.error = '';
    this.draft = { authentication, credential_action, endpoint_url, review_version: this.proposal.review_version };
  }

  changeEndpoint = (url: string): void => {
    const settings = this.settings;
    if (settings && !this.endpointLocked) this.edit(settings.authentication, settings.credential_action, url);
  };

  changeAction = (action: string): void => {
    const current = this.proposal?.current_authentication;
    const settings = this.settings;
    if (!current || !settings || !this.proposal || current.auth_type === 'oauth') return;
    if (action === 'preserve') {
      this.edit(current, action, current.auth_type === 'none' ? settings.endpoint_url : this.proposal.current_endpoint_url);
    } else if (action === 'remove' && current.auth_type === 'static_bearer') {
      this.edit({ auth_type: 'none', authorization_mode: 'shared' }, action, settings.endpoint_url);
    } else if (action === 'replace') {
      this.edit(current.auth_type === 'static_bearer' ? current : {
        auth_type: 'static_bearer', authorization_mode: 'shared', header_type: 'bearer', custom_header_name: ''
      }, action, settings.endpoint_url);
    }
  };

  changeHeader = (header: string, name = ''): void => {
    const settings = this.settings;
    const parsed = downstreamMcpHeaderTypeSchema.safeParse(header);
    if (!parsed.success || settings?.credential_action !== 'replace' || settings.authentication.auth_type !== 'static_bearer') return;
    this.edit({ ...settings.authentication, header_type: parsed.data, custom_header_name: name }, 'replace', settings.endpoint_url);
  };

  reprepare = async (): Promise<void> => {
    if (!this.draft || !this.proposal || this.busy || this.#controller.signal.aborted) return;
    const currentEndpoint = this.proposal.current_endpoint_url;
    const parsed = mcpCorrectionSchema(currentEndpoint).safeParse(this.draft);
    if (!parsed.success) {
      this.error = 'Check the public endpoint and authentication header. Do not include credentials.';
      return;
    }
    this.busy = true;
    this.error = '';
    try {
      const updated = await this.api.reprepare(this.id, parsed.data, currentEndpoint, this.#controller.signal);
      if (this.#controller.signal.aborted) return;
      if (updated.connector_id !== this.proposal.connector_id || updated.expires_at !== this.proposal.expires_at) {
        this.failed = true;
        this.proposal = undefined;
        return;
      }
      this.proposal = updated;
      this.draft = undefined;
    } catch (error) {
      if (this.#controller.signal.aborted) return;
      const message = connectionRejection(error);
      if (message) this.error = message;
      else {
        this.failed = true;
        this.proposal = undefined;
      }
    } finally {
      this.busy = false;
    }
  };

  dispose = (): void => {
    this.#controller.abort();
    this.#handoff.dispose();
  };

  load = async (): Promise<void> => {
    if (this.busy) return;
    this.busy = true;
    this.failed = false;
    this.draft = undefined;
    this.confirmed = false;
    this.error = '';
    try {
      const proposal = await this.#handoff.resume(this.id);
      if (proposal?.operation === 'create') await this.configure(this.id);
      else this.proposal = proposal;
    } catch {
      this.failed = true;
    } finally {
      this.busy = false;
    }
  };

  cancel = async (): Promise<void> => {
    if (this.busy || !this.proposal) return;
    this.busy = true;
    await this.#handoff.cancel(this.id);
    this.busy = false;
  };

  approve = async (data: FormData): Promise<void> => {
    const proposal = this.proposal;
    if (!proposal || this.draft || this.busy || this.#controller.signal.aborted) return;
    if (this.requiresConsent && !this.confirmed) {
      this.error = 'Confirm the permanent loss of saved credentials before approving.';
      return;
    }
    this.confirmed = false;
    const body = this.approval(proposal, data);
    if (!body) return;
    this.busy = true;
    this.error = '';
    try {
      if (!await this.#handoff.current(proposal) || this.#controller.signal.aborted) return;
      const result = await this.api.approve(this.id, body, this.#controller.signal);
      if (!this.#controller.signal.aborted) this.openConnector(result.connector_id);
    } catch (error) {
      if (this.#controller.signal.aborted) return;
      const message = connectionRejection(error);
      if (message) {
        this.error = proposal.credential_action === 'replace' ? `${message} Re-enter the token before approving.` : message;
        return;
      }
      this.proposal = undefined;
      this.failed = true;
    } finally {
      this.busy = false;
    }
  };

  private approval(proposal: McpConfiguration, data: FormData): McpApproval | undefined {
    const auth = proposal.authentication;
    if (data.get('endpoint_url') !== proposal.endpoint_url ||
      (proposal.credential_action === 'replace' && auth.auth_type === 'static_bearer' && auth.header_type === 'custom'
        && data.get('custom_header_name') !== auth.custom_header_name)) {
      this.error = this.endpointLocked ? 'The endpoint must stay unchanged when keeping credentials.' : 'Review changes before approving.';
      return;
    }
    const result = mcpApprovalSchema.safeParse({
      review_version: proposal.review_version,
      endpoint_url: proposal.endpoint_url,
      display_name: data.get('display_name'),
      tool_name_prefix: data.get('tool_name_prefix'),
      capability_description: data.get('capability_description'),
      public_path: data.get('public_path'),
      authentication: proposal.authentication,
      credential_action: proposal.credential_action,
      bearer_token: data.get('bearer_token') ?? ''
    });
    if (result.success) return result.data;
    this.error = 'Check the endpoint, connector details and required credentials.';
  }
}
