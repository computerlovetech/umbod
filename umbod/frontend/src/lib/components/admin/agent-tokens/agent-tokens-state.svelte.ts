import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
import { sameMembership, type AgentMembership, type AgentTokenMetadata, type IssuedAgentToken } from '#lib/admin/agent-tokens/domain/schemas.js';
import type { AgentTokens } from '#lib/admin/agent-tokens/port.js';
import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { defaultTokenExpiration, isTokenExpirationChoice, timestampForTokenExpiration, tokenExpirationOptions, type TokenExpirationChoice } from '#lib/components/shared/token-expiration.js';
import { formText } from '#lib/admin/form-data-text.js';

type TokenDialog =
  | { kind: 'closed' | 'create' }
  | { kind: 'edit' | 'rotate' | 'revoke' | 'delete'; agent: AgentTokenMetadata }
  | { kind: 'issued'; token: string; title: string };

export class AgentTokensState {
  dialog = $state.raw<TokenDialog>({ kind: 'closed' });
  agents = $state.raw<readonly AgentTokenMetadata[]>([]);
  pending = $state(false);
  error = $state('');
  selected = $state.raw<AgentMembership[]>([]);
  dirty = $state(false);
  readonly staleSelection = $derived(this.selected.some((pair) => !this.isCurrent(pair)));
  expiration = $state<TokenExpirationChoice>(defaultTokenExpiration);
  readonly expirationOptions = tokenExpirationOptions;
  private disposed = false;
  private observedTime = $state(0);

  constructor(
    private readonly api: AgentTokens,
    agents: readonly AgentTokenMetadata[],
    readonly groups: readonly CatalogueGroup[],
    private readonly now: () => number = Date.now
  ) {
    this.agents = agents;
    this.observedTime = this.now();
  }

  observeExpiry = (): (() => void) => {
    const timer = setInterval(() => { this.observedTime = this.now(); }, 15_000);
    return () => clearInterval(timer);
  };

  statusOf = (agent: AgentTokenMetadata): AgentTokenMetadata['status'] =>
    agent.status === 'active' && agent.expires_at !== null && Date.parse(agent.expires_at) <= this.observedTime ? 'expired' : agent.status;

  private currentGroup(pair: AgentMembership, agent?: AgentTokenMetadata): CatalogueGroup | undefined {
    if (agent?.stale_memberships.some((stale) => sameMembership(pair, stale))) return undefined;
    return this.groups.find((option) => sameMembership(option, pair));
  }

  isCurrent = (pair: AgentMembership): boolean =>
    !!this.currentGroup(pair, this.dialog.kind === 'edit' ? this.dialog.agent : undefined);

  staleGroups = (agent: AgentTokenMetadata): AgentMembership[] =>
    agent.memberships.filter((pair) => !this.currentGroup(pair, agent));

  groupLabels = (agent: AgentTokenMetadata): string => agent.memberships
    .map((pair) => this.currentGroup(pair, agent)?.label).filter(Boolean).join(', ');

  markDirty = (): void => { this.dirty = true; };

  isSelected = (pair: AgentMembership): boolean => this.selected.some((group) => sameMembership(pair, group));

  toggle = (pair: AgentMembership): void => {
    this.markDirty();
    this.selected = this.isSelected(pair)
      ? this.selected.filter((group) => !sameMembership(group, pair))
      : [...this.selected, { group_id: pair.group_id, instance_id: pair.instance_id }];
  };

  selectExpiration = (value: string): void => {
    this.markDirty();
    if (isTokenExpirationChoice(value)) this.expiration = value;
  };

  openCreate = (): void => this.open({ kind: 'create' });

  openEdit = (agent: AgentTokenMetadata): void => this.open({ kind: 'edit', agent });

  openRotate = (agent: AgentTokenMetadata): void => {
    if (!this.staleGroups(agent).length) this.open({ kind: 'rotate', agent });
  };

  openRevoke = (agent: AgentTokenMetadata): void => this.open({ kind: 'revoke', agent });

  canDelete = (agent: AgentTokenMetadata): boolean => agent.status === 'revoked';

  openDelete = (agent: AgentTokenMetadata): void => {
    if (this.canDelete(agent)) this.open({ kind: 'delete', agent });
  };

  close = (): void => {
    if (this.pending) return;
    this.dirty = false;
    this.dialog = { kind: 'closed' };
    this.error = '';
  };

  dispose = (): void => {
    this.disposed = true;
    this.dialog = { kind: 'closed' };
  };

  save = async (fields: FormData): Promise<void> => {
    const dialog = this.dialog;
    if (dialog.kind !== 'create' && dialog.kind !== 'edit' && dialog.kind !== 'rotate') return;
    const expires_at = timestampForTokenExpiration(this.expiration, this.now());
    if (dialog.kind === 'rotate') {
      await this.run(async (): Promise<void> => {
        this.showIssued(await this.api.rotate(dialog.agent.agent_id, { expires_at }), 'Agent token rotated');
      });
      return;
    }
    const display_name = formText(fields, 'display_name').trim();
    if (!display_name || this.staleSelection) {
      this.error = 'Enter an agent name and remove any stale memberships.';
      return;
    }
    const memberships = this.selected;
    await this.run(async (): Promise<void> => {
      if (dialog.kind === 'edit') {
        const updated = await this.api.update(dialog.agent.agent_id, {
          display_name, memberships, expected_revision: dialog.agent.revision
        });
        if (this.disposed) return;
        this.agents = this.agents.map((agent) => agent.agent_id === updated.agent_id ? updated : agent);
        this.dialog = { kind: 'closed' };
        return;
      }
      this.showIssued(await this.api.create({ display_name, memberships, expires_at }), 'Agent created');
    });
  };

  revoke = async (): Promise<void> => {
    const dialog = this.dialog;
    if (dialog.kind !== 'revoke') return;
    await this.run(async (): Promise<void> => {
      await this.api.revoke(dialog.agent.agent_id);
      if (this.disposed) return;
      this.agents = this.agents.map((agent): AgentTokenMetadata =>
        agent.agent_id === dialog.agent.agent_id ? { ...agent, revision: agent.revision + 1, status: 'revoked' } : agent
      );
      this.dialog = { kind: 'closed' };
    });
  };

  deleteRevoked = async (): Promise<void> => {
    const dialog = this.dialog;
    if (dialog.kind !== 'delete') return;
    const { agent_id, credential_id } = dialog.agent;
    await this.run(async (): Promise<void> => {
      await this.api.deleteRevoked(agent_id, credential_id);
      if (this.disposed) return;
      this.agents = this.agents.filter((agent) => agent.agent_id !== agent_id || agent.credential_id !== credential_id);
      this.dialog = { kind: 'closed' };
    });
  };

  private open(dialog: TokenDialog): void {
    if (this.disposed || this.pending || this.dialog.kind !== 'closed') return;
    this.error = '';
    this.selected = dialog.kind === 'edit' ? dialog.agent.memberships : [];
    this.dirty = false;
    this.expiration = defaultTokenExpiration;
    this.dialog = dialog;
  }

  private showIssued(issued: IssuedAgentToken, title: string): void {
    if (this.disposed) return;
    this.agents = [issued.metadata, ...this.agents.filter((agent) => agent.agent_id !== issued.metadata.agent_id)];
    this.dialog = { kind: 'issued', token: issued.token, title };
  }

  private async run(operation: () => Promise<void>): Promise<void> {
    if (this.disposed || this.pending) return;
    this.pending = true;
    this.error = '';
    try {
      await operation();
    } catch (failure) {
      if (this.disposed) return;
      const conflict = failure instanceof HttpError && [404, 409].includes(failure.status);
      this.dialog = { kind: 'closed' };
      try {
        const agents = await this.api.list();
        if (!this.disposed) {
          this.agents = agents;
          this.error = conflict
            ? 'The agent or group has changed. Reload the page before trying again.'
            : 'The agent change could not be confirmed. Check the list before trying again.';
        }
      } catch {
        if (!this.disposed) this.error = 'The agent change could not be confirmed. Reload the page before trying again.';
      }
    } finally {
      this.dirty = false;
      this.pending = false;
    }
  }
}
