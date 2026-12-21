import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import { downstreamMcpPublicPathPrefix } from '#lib/admin/downstream-mcp-connectors.js';
import { mcpSetupIdSchema, type McpProposal, type McpSetup, type McpSetupReview } from '#lib/admin/mcp-setup.js';

export const setupMessages = {
  expired: 'This setup request expired. Request a new setup link.',
  cancelled: 'This setup request was cancelled.',
  configuration_changed: 'This connector changed after setup was requested. Request a new setup link.',
  deleted: 'This connector was deleted.'
};

export function authenticationLabel(auth: McpProposal['authentication']): string {
  switch (auth.auth_type) {
    case 'unspecified': return 'Not specified';
    case 'none': return 'No credentials';
    case 'oauth': return auth.authorization_mode === 'personal' ? 'Personal OAuth' : 'Shared OAuth';
    case 'static_bearer': return auth.header_type === 'custom'
      ? `Shared token · ${auth.custom_header_name || 'Custom header'}`
      : auth.header_type === 'basic' ? 'Shared token · Basic' : 'Shared token · Bearer';
  }
}

export interface McpRegistration {
  id: string;
  toolNamePrefix: string;
  pathSuffix: string;
  current: () => Promise<boolean>;
}

export interface McpWizardHandoff extends McpRegistration {
  authentication: McpProposal['authentication'];
  displayName: string;
  description: string;
  endpointUrl: string;
  cancel: () => Promise<void>;
}

type Outcome = Exclude<McpSetupReview, McpProposal> | { status: 'failed' };

export class McpHandoff {
  #controller = new AbortController();

  constructor(
    private readonly api: Pick<McpSetup, 'get' | 'cancel'>,
    private readonly finish: (outcome: Outcome) => void,
    private readonly accessLost?: () => void
  ) {}

  dispose(): void { this.#controller.abort(); }

  stopPending(): void {
    this.#controller.abort();
    this.#controller = new AbortController();
  }

  async cancel(id: string): Promise<void> {
    await this.request(id, 'cancel');
  }

  resume(id: string): Promise<McpProposal | undefined> {
    return this.request(id, 'get');
  }

  private async request(id: string, action: 'get' | 'cancel'): Promise<McpProposal | undefined> {
    if (this.#controller.signal.aborted) return;
    if (!mcpSetupIdSchema.safeParse(id).success) { this.finish({ status: 'failed' }); return; }
    this.stopPending();
    const { signal } = this.#controller;
    const result = await this.api[action](id, signal).catch((cause: unknown) => {
      if (!signal.aborted && (cause instanceof AuthenticationRequiredError || cause instanceof HttpError && [401, 403].includes(cause.status))) this.accessLost?.();
      return undefined;
    });
    if (signal.aborted) return;
    if (result?.status === 'waiting_for_user') {
      if (Date.parse(result.expires_at) > Date.now()) return result;
      this.finish({ status: 'needs_attention', reason: 'expired' });
    } else this.finish(result ?? { status: 'failed' });
  }

  async current(proposal: McpProposal): Promise<boolean> {
    const latest = await this.resume(proposal.setup_id);
    if (!latest) return false;
    const matches = latest.operation === proposal.operation && latest.connector_id === proposal.connector_id
      && (latest.operation !== 'configure' || (proposal.operation === 'configure'
        && latest.review_version === proposal.review_version && latest.current_endpoint_url === proposal.current_endpoint_url
        && JSON.stringify(latest.current_authentication) === JSON.stringify(proposal.current_authentication)))
      && latest.credential_action === proposal.credential_action && latest.credential_configured === proposal.credential_configured
      && JSON.stringify(latest.authentication) === JSON.stringify(proposal.authentication)
      && latest.endpoint_url === proposal.endpoint_url && latest.display_name === proposal.display_name
      && latest.capability_description === proposal.capability_description && latest.tool_name_prefix === proposal.tool_name_prefix
      && latest.public_path === proposal.public_path;
    if (!matches) this.finish({ status: 'failed' });
    return matches;
  }

  wizard(proposal: Extract<McpProposal, { operation: 'create' }>): McpWizardHandoff {
    const id = proposal.setup_id;
    return {
      id,
      authentication: proposal.authentication,
      displayName: proposal.display_name,
      description: proposal.capability_description,
      endpointUrl: proposal.endpoint_url,
      toolNamePrefix: proposal.tool_name_prefix,
      pathSuffix: proposal.public_path.slice(downstreamMcpPublicPathPrefix.length),
      cancel: (): Promise<void> => this.cancel(id),
      current: (): Promise<boolean> => this.current(proposal)
    };
  }
}
