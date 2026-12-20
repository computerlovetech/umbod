<script lang="ts">
  import { untrack } from 'svelte';
  import type { AdminApi } from '#lib/admin/infrastructure/admin-api.js';
  import { SetupReviewState } from '#lib/admin/skill-sources/setup-review-state.svelte.js';
  import GitHubSetupEditor from './GitHubSetupEditor.svelte';
  import SkillSetupReview from './SkillSetupReview.svelte';

  let { id, api }: { id: string; api: Pick<AdminApi, 'skillSourceSetups' | 'gitHubAppConnections'> } = $props();
  const state = untrack(() => new SetupReviewState(id, api.skillSourceSetups));
  type Pending = Extract<SetupReviewState['review'], { status: 'waiting_for_user' }>;
  const editors = $derived({
    github: { fields: GitHubSetupEditor, api: api.gitHubAppConnections, selector: 'repository URL, Git ref or directory' }
  });
</script>

<SkillSetupReview {state} selector={(type: keyof typeof editors) => editors[type].selector}>
  {#snippet editor(review: Pending)}
    {@const registration = editors[review.proposal.source.type]}
    <registration.fields api={registration.api} draft={review.draft} disabled={state.locked} issues={state.issues} change={state.change} />
  {/snippet}
</SkillSetupReview>
