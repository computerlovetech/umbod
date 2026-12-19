import type { Component } from 'svelte';
import type { PortableSetupApproval, PortableSetupApprovalField, PortableSetupReview } from '#lib/admin/portable-connectors/domain/portable-setup.js';
import { targetViews } from '#lib/components/domains/connectors/portable/target-views.js';
import HttpSetupTargets from './HttpSetupTargets.svelte';
import { HttpSetupDraft } from './http-setup-draft.js';

type Pending = Extract<PortableSetupReview, { status: 'waiting_for_user' }>;
type Create = (review: Pending, change: () => void) => SetupDraft;

export interface SetupDraft {
  readonly populated: boolean;
  validate(): string | undefined;
  approval(): Partial<Omit<PortableSetupApproval, 'configuration'>>;
  reject(fields: readonly PortableSetupApprovalField[]): void;
  clear(): void;
  retry(): Create;
}

type SetupView = {
  kind: string;
  View: Component<{ draft: SetupDraft }>;
  create: Create;
};

const views = targetViews<SetupView>({
  kind: 'http', View: HttpSetupTargets, create: (review, change) => new HttpSetupDraft(review.http_targets, change)
});

export type Retry = ReadonlyMap<string, Create>;

export function setupTargets(review: Pending, change: () => void, retry: Retry | undefined): readonly {
  kind: string; View: SetupView['View']; draft: SetupDraft;
}[] {
  return views.map(({ kind, View, create }) => ({ kind, View, draft: (retry?.get(kind) ?? create)(review, change) }));
}
