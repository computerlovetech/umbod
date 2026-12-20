import { httpAuthenticationLabels } from '#lib/components/domains/connectors/portable/portable-setup-presentation.js';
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

  get effects(): RevisionDraft['effects'] {
    return this.dependencies.targets.map(({ target_id: target, origin, action, authentication_type, binding_exists }) => {
      const current = origin && authentication_type ? `${origin} · ${httpAuthenticationLabels[authentication_type]}` : '';
      const existing = current || 'the unavailable binding';
      const draft = this.drafts.get(target);
      if (draft) {
        const replacement = `${draft.destination} · ${httpAuthenticationLabels[draft.authenticationType]}`;
        const summary = binding_exists
          ? `Permanently replace ${existing} and discard its saved credentials. Use ${replacement}.`
          : `Configure ${replacement}.`;
        return { target, summary, permanent: binding_exists };
      }
      if (action === 'remove') {
        if (!binding_exists) return { target, summary: 'Remove the unconfigured target.', permanent: false };
        const binding = current ? `the binding for ${current}` : existing;
        return { target, summary: `Permanently delete ${binding} and any saved credentials.`, permanent: true };
      }
      return { target, summary: `Keep ${current} and any saved credentials.`, permanent: false };
    });
  }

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
