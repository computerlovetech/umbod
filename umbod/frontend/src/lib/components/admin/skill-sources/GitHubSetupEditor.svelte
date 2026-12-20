<script lang="ts">
  import { onDestroy, untrack } from 'svelte';
  import { GitHubAppConnectionsState } from '#lib/admin/skill-sources/github-app-connections-state.svelte.js';
  import type { GitHubAppConnections } from '#lib/admin/skill-sources/github-app-connections-port.js';
  import { githubSourceStrategy as strategy } from '#lib/admin/skill-sources/github-source-strategy.js';
  import type {
    EditableSkillSourceField, SkillSourceDraft, SkillSourceIssues, SourceConnection
  } from '#lib/admin/skill-sources/skill-source-state-model.js';
  import GitHubSourceFields from './GitHubSourceFields.svelte';

  let { api, draft, disabled, issues, change }: {
    api: GitHubAppConnections;
    draft: SkillSourceDraft;
    disabled: boolean;
    issues?: SkillSourceIssues;
    change: (draft: SkillSourceDraft) => void;
  } = $props();

  const connections = new GitHubAppConnectionsState(untrack(() => api));
  onDestroy(connections.dispose);

  function choose(connection: SourceConnection): void {
    const edits = strategy.connectionEdits(draft, connection);
    change(edits.reduce((current, [field, value]) => strategy.change(current, field, value, false), draft));
  }
</script>

<strong>GitHub</strong>
<GitHubSourceFields {draft} {disabled} {issues} {connections} onConnection={choose}
  change={(field: EditableSkillSourceField, value: string) => change(strategy.change(draft, field, value, false))}
  changeAccess={(access: string) => change(strategy.changeAccess(draft, access))} />
