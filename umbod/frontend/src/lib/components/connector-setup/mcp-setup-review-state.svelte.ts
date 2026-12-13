import { mcpApprovalSchema, type McpApproval, type McpConfiguration, type McpSetup, type McpSetupReview } from '#lib/admin/mcp-setup.js';
import { McpHandoff } from '../admin/downstream-mcp-connectors/mcp-handoff.js';

export class McpSetupReviewState {
  review = $state.raw<Extract<McpSetupReview, { status: 'needs_attention' }>>();
  proposal = $state.raw<McpConfiguration>();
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
    return this.proposal?.credential_action === 'preserve' && this.proposal.authentication.auth_type !== 'none';
  }

  dispose = (): void => {
    this.#controller.abort();
    this.#handoff.dispose();
  };

  load = async (): Promise<void> => {
    if (this.busy) return;
    this.busy = true;
    this.failed = false;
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
    if (!proposal || this.busy || this.#controller.signal.aborted) return;
    const body = this.approval(proposal, data);
    if (!body) return;
    this.busy = true;
    this.error = '';
    try {
      if (!await this.#handoff.current(proposal) || this.#controller.signal.aborted) return;
      const result = await this.api.approve(this.id, body, this.#controller.signal);
      if (!this.#controller.signal.aborted) this.openConnector(result.connector_id);
    } catch {
      this.proposal = undefined;
      this.failed = true;
    } finally {
      this.busy = false;
    }
  };

  private approval(proposal: McpConfiguration, data: FormData): McpApproval | undefined {
    if (this.endpointLocked && data.get('endpoint_url') !== proposal.endpoint_url) {
      this.error = 'The endpoint must stay unchanged when keeping credentials.';
      return;
    }
    const result = mcpApprovalSchema.safeParse({
      endpoint_url: data.get('endpoint_url'),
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
