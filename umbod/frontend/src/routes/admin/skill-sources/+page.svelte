<script lang="ts">
  import { onMount } from 'svelte';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import { interpretSkillSourceError } from '#lib/admin/skill-sources/skill-source-state-errors.js';
  import { interpretSkillSourceSyncError } from '#lib/admin/skill-sources/skill-source-sync-errors.js';
  import { SkillSourcesState } from '#lib/admin/skill-sources/skill-sources-state.svelte.js';
  import SkillSourcesScreen from '#lib/components/admin/skill-sources/SkillSourcesScreen.svelte';

  const api = adminApi().skillSources;
  const state = new SkillSourcesState(api, interpretSkillSourceError, api, interpretSkillSourceSyncError);
  onMount(() => {
    void state.refreshList();
    return state.dispose;
  });
</script>

<svelte:head><title>Skill Sources · Administration</title></svelte:head>

<SkillSourcesScreen {state} />
