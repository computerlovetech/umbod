<script lang="ts">
  import GitHubIcon from '#lib/components/shared/GitHubIcon.svelte';

  let { name, reference }: { name: string; reference: string } = $props();
</script>

<div class="identity">
  <span class="icon"><GitHubIcon /></span>
  <div class="copy">
    <strong>{name}</strong>
    {#if reference}<div class="reference">{reference}</div>{/if}
  </div>
</div>

<style>
  .identity { align-items: center; display: flex; gap: .75rem; }
  .icon { color: var(--admin-muted); flex-shrink: 0; font-size: 1.5rem; }
  .copy { min-width: 0; overflow-wrap: anywhere; }
  .reference { color: var(--admin-muted); font-size: .85rem; }
</style>
