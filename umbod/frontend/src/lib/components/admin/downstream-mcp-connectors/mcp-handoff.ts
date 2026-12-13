import { downstreamMcpPublicPathPrefix } from '#lib/admin/downstream-mcp-connectors.js';
import { mcpSetupIdSchema, type McpProposal, type McpSetup, type McpSetupReview } from '#lib/admin/mcp-setup.js';

export const setupMessages = {
  expired: 'This setup request expired. Request a new setup link.',
  cancelled: 'This setup request was cancelled.',
  deleted: 'This connector was deleted.'
};

export interface McpRegistration {
  id: string;
  toolNamePrefix: string;
  pathSuffix: string;
  current: () => Promise<boolean>;
}

export interface McpWizardHandoff extends McpRegistration {
  displayName: string;
  description: string;
  endpointUrl: string;
  cancel: () => Promise<void>;
}

type Outcome = Exclude<McpSetupReview, McpProposal> | { status: 'failed' };

export class McpHandoff {
  #controller = new AbortController();

  constructor(
    private readonly api: McpSetup,
    private readonly finish: (outcome: Outcome) => void
  ) {}

  dispose(): void { this.#controller.abort(); }

  stopPending(): void {
    this.#controller.abort();
    this.#controller = new AbortController();
  }

  resume(id: string): Promise<McpProposal | undefined> {
    return this.request(id, 'get');
  }

  private async request(id: string, action: 'get' | 'cancel'): Promise<McpProposal | undefined> {
    if (this.#controller.signal.aborted) return;
    if (!mcpSetupIdSchema.safeParse(id).success) { this.finish({ status: 'failed' }); return; }
    this.stopPending();
    const { signal } = this.#controller;
    const result = await this.api[action](id, signal).catch(() => undefined);
    if (signal.aborted) return;
    if (result?.status === 'waiting_for_user') {
      if (Date.parse(result.expires_at) > Date.now()) return result;
      this.finish({ status: 'needs_attention', reason: 'expired' });
    } else this.finish(result ?? { status: 'failed' });
  }

  private async current(proposal: McpProposal): Promise<boolean> {
    const latest = await this.resume(proposal.setup_id);
    if (!latest) return false;
    const matches = latest.endpoint_url === proposal.endpoint_url && latest.display_name === proposal.display_name
      && latest.capability_description === proposal.capability_description && latest.tool_name_prefix === proposal.tool_name_prefix
      && latest.public_path === proposal.public_path;
    if (!matches) this.finish({ status: 'failed' });
    return matches;
  }

  wizard(proposal: McpProposal): McpWizardHandoff {
    const id = proposal.setup_id;
    return {
      id,
      displayName: proposal.display_name,
      description: proposal.capability_description,
      endpointUrl: proposal.endpoint_url,
      toolNamePrefix: proposal.tool_name_prefix,
      pathSuffix: proposal.public_path.slice(downstreamMcpPublicPathPrefix.length),
      cancel: async (): Promise<void> => { await this.request(id, 'cancel'); },
      current: (): Promise<boolean> => this.current(proposal)
    };
  }
}
