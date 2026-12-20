<script lang="ts">
  import { page } from '$app/state';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import SkillSetupPage from '#lib/components/admin/skill-sources/SkillSetupPage.svelte';

  const api = adminApi();
</script>

<svelte:head>
  <title>Review skill source · Administration</title>
  <meta name="referrer" content="strict-origin" />
  <meta name="robots" content="noindex, nofollow" />
</svelte:head>

{#key page.params.setupId}
  <SkillSetupPage id={page.params.setupId ?? ''} {api} />
{/key}
