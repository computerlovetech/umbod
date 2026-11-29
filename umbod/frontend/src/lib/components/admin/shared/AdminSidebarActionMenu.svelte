<script lang="ts">
  import type { Snippet } from 'svelte';
  import ActionMenu from '#lib/components/shared/ActionMenu.svelte';

  let { open, label, tooltip = 'More actions', menu, onopenchange }: { open: boolean; label: string; tooltip?: string; menu: Snippet; onopenchange: (open: boolean) => void } = $props();
</script>

<ActionMenu {open} {label} {tooltip} {menu} {onopenchange}>
  {#snippet trigger()}⋯{/snippet}
</ActionMenu>
