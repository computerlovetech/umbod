import type { McpSetup, McpSetupReview } from '#lib/admin/mcp-setup.js';
import { McpHandoff } from '../admin/downstream-mcp-connectors/mcp-handoff.js';

export class McpSetupReviewState {
  review = $state.raw<Extract<McpSetupReview, { status: 'needs_attention' }>>();
  failed = $state(false);
  readonly #handoff: McpHandoff;
  #busy = false;

  constructor(
    private readonly id: string,
    api: McpSetup,
    openConnector: (id: string) => void,
    private readonly configure: (id: string) => Promise<void>
  ) {
    this.#handoff = new McpHandoff(api, (outcome) => {
      if (outcome.status === 'registered') openConnector(outcome.connector_id);
      else if (outcome.status === 'failed') this.failed = true;
      else this.review = outcome;
    });
  }

  dispose = (): void => this.#handoff.dispose();

  load = async (): Promise<void> => {
    if (this.#busy) return;
    this.#busy = true;
    this.failed = false;
    try {
      if (await this.#handoff.resume(this.id)) await this.configure(this.id);
    } catch {
      this.failed = true;
    } finally {
      this.#busy = false;
    }
  };
}
