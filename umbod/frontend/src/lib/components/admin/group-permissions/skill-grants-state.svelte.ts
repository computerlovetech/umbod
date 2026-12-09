import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { GroupSkillGrants } from '#lib/admin/skill-grants/port.js';
import { skillGrantRows, type SkillGrantRow } from './skill-grant-rows.js';

type SkillGrantsView =
  | { kind: 'idle' }
  | { kind: 'loading'; groupId: string }
  | { kind: 'unavailable'; groupId: string }
  | { kind: 'denied'; groupId: string }
  | { kind: 'ready'; groupId: string; items: readonly SkillGrantRow[] };

export class SkillGrantsState {
  private current = $state.raw<Readonly<SkillGrantsView>>({ kind: 'idle' });
  private request: AbortController | null = null;

  constructor(private readonly grants: GroupSkillGrants) {}

  get view(): Readonly<SkillGrantsView> { return this.current; }

  show(groupId: string | null): void {
    if (groupId === null) {
      this.hide();
      return;
    }
    if (this.current.kind !== 'idle' && this.current.groupId === groupId) return;
    void this.load(groupId);
  }

  hide(): void {
    this.request?.abort();
    this.request = null;
    this.current = { kind: 'idle' };
  }

  retry = (): void => {
    if (this.current.kind === 'unavailable') void this.load(this.current.groupId);
  };

  private async load(groupId: string): Promise<void> {
    this.request?.abort();
    const request = new AbortController();
    this.request = request;
    this.current = { kind: 'loading', groupId };
    try {
      const result = await this.grants.listForGroup(groupId, request.signal);
      if (request.signal.aborted) return;
      this.current = result.group_id === groupId
        ? { kind: 'ready', groupId, items: skillGrantRows(result.items) }
        : { kind: 'unavailable', groupId };
    } catch (error) {
      const denied = error instanceof AuthenticationRequiredError || (error instanceof HttpError && [401, 403].includes(error.status));
      if (!request.signal.aborted) this.current = { kind: denied ? 'denied' : 'unavailable', groupId };
    } finally {
      if (this.request === request) this.request = null;
    }
  }
}
