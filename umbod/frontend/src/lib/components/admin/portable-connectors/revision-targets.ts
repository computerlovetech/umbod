import type { Component } from 'svelte';
import type { PortableRevisionApply, PortableRevisionReport } from '#lib/admin/portable-connectors/domain/revision.js';
import { targetViews } from '#lib/components/domains/connectors/portable/target-views.js';
import { HttpRevisionDraft } from './http-revision-draft.js';
import HttpDependencies from './PortableRevisionDependencies.svelte';

export interface RevisionDraft {
  readonly valid: boolean;
  readonly effects: readonly { target: string; summary: string; permanent: boolean }[];
  clear(): void;
  apply(command: PortableRevisionApply): PortableRevisionApply;
}

type Review = {
  kind: string;
  View: Component<{ review: RevisionDraft; applying: boolean }>;
  create: (report: PortableRevisionReport, invalidate: () => void) => RevisionDraft | undefined;
};

const reviews = targetViews<Review>({
  kind: 'http', View: HttpDependencies,
  create: (report, invalidate) => report.dependencies
    ? new HttpRevisionDraft(report.dependencies, report.blockers.length > 0, invalidate) : undefined
});

export function revisionTargets(report: PortableRevisionReport, invalidate: () => void): readonly {
  kind: string; View: Review['View']; review: RevisionDraft;
}[] {
  return reviews.flatMap(({ kind, View, create }) => {
    const review = create(report, invalidate);
    return review ? [{ kind, View, review }] : [];
  });
}
