<script lang="ts">
  import { onMount } from 'svelte';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import { GitHubAppConnectionsState } from '#lib/admin/skill-sources/github-app-connections-state.svelte.js';
  import { interpretSkillSourceError } from '#lib/admin/skill-sources/skill-source-state-errors.js';
  import { interpretSkillSourceSyncError } from '#lib/admin/skill-sources/skill-source-sync-errors.js';
  import { SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
  import SkillSourcesScreen from '#lib/components/admin/skill-sources/SkillSourcesScreen.svelte';

  const api = adminApi();
  const connections = new GitHubAppConnectionsState(api.gitHubAppConnections);
  const state = new SkillSourcesState(api.skillSources, interpretSkillSourceError, api.skillSources, interpretSkillSourceSyncError);
  onMount(() => {
    void state.refreshList();
    void connections.refresh();
    return () => {
      state.dispose();
      connections.dispose();
    };
  });
</script>

<svelte:head><title>Skill Sources · Administration</title></svelte:head>

<SkillSourcesScreen {state} {connections} />
