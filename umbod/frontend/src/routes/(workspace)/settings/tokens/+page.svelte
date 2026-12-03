<script lang="ts">
  import PersonalTokens from '#lib/components/settings/PersonalTokens.svelte';
  import type { PageProps } from './$types';

  let { data }: PageProps = $props();
</script>

<svelte:head><title>Access tokens · {data.sessionPresentation.settings.title} · Umbod</title></svelte:head>

<PersonalTokens />
