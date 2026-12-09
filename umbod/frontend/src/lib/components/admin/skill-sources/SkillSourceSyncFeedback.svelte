<script lang="ts">
  import type { SkillSourceSyncState } from '#lib/admin/skill-sources/skill-source-sync-state.svelte.js';

  let { view }: { view: SkillSourceSyncState['view'] } = $props();

  const messages: Readonly<Record<NonNullable<SkillSourceSyncState['view']['issue']>, string>> = {
    source_not_found: 'This skill source no longer exists.',
    stale_preview: 'The configuration or publication changed. Check status and create a new preview.',
    candidate_not_pending: 'This preview is no longer available. Check status and create a new preview.',
    storage_unavailable: 'Skill source storage is unavailable. Try again later.',
    source_unavailable: 'The GitHub repository could not be reached. Check the configuration or try again.',
    access_denied: 'GitHub denied access to this repository. Check that the repository is public.',
    unsupported_access: 'This source does not support public GitHub sync.',
    source_limit_exceeded: 'The repository or skill directory exceeds the sync limits.',
    ref_not_found: 'The saved Git ref was not found.',
    directory_not_found: 'The saved directory was not found at this Git ref.',
    invalid_skill: 'At least one skill in the saved directory is invalid.',
    duplicate_skill_name: 'The saved directory contains duplicate skill names.',
    upstream_rate_limited: 'GitHub is rate limiting requests. Wait and try again.',
    upstream_timed_out: 'GitHub took too long to respond. Try again.',
    unavailable: 'The sync service could not complete the request.'
  };
</script>

{#if view.configurationChanged}
  <p class="admin-message admin-message-error" role="alert">The saved configuration changed. Reload the latest configuration before checking GitHub.</p>
{/if}
{#if view.uncertain}
  <p class="admin-message admin-message-error" role="alert">Publication could not be confirmed. Check status before continuing.</p>
{:else if view.issue}
  <p class="admin-message admin-message-error" role="alert">{messages[view.issue]}</p>
{/if}
