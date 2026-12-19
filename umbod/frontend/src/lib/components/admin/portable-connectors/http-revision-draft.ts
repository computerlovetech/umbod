import { httpTargetInput } from '#lib/admin/portable-connectors/domain/http-authentication.js';
import type { PortableRevisionApply, PortableRevisionDependencies } from '#lib/admin/portable-connectors/domain/revision.js';
import { HttpTargetDraft } from '#lib/components/domains/connectors/portable/http-target-draft.svelte.js';
import type { RevisionDraft } from './revision-targets.js';

export class HttpRevisionDraft implements RevisionDraft {
  readonly drafts: ReadonlyMap<string, HttpTargetDraft>;

  constructor(readonly dependencies: PortableRevisionDependencies, blocked: boolean, invalidate: () => void) {
    const targets = blocked ? [] : dependencies.targets.filter(({ action }) => action === 'configure');
    this.drafts = new Map(targets.map((target) => [
      target.target_id, new HttpTargetDraft(target, '', 'none', invalidate)
    ]));
  }

  get valid(): boolean { return [...this.drafts.values()].every((draft) => draft.valid); }

  clear(): void {
    for (const draft of this.drafts.values()) draft.clearToken();
  }

  apply(command: PortableRevisionApply): PortableRevisionApply {
    return {
      ...command, review_id: this.dependencies.review_id,
      http_authentication: Object.fromEntries([...this.drafts].map(([id, draft]) => [id, httpTargetInput(draft)]))
    };
  }
}
