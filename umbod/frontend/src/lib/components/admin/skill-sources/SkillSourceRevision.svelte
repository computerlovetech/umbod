<script lang="ts">
  let { revision }: { revision: number } = $props();
</script>

<div>GitHub · Revision {revision}</div>

<style>
  div { color: var(--admin-muted); font-size: .85rem; }
</style>
