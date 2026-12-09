<script lang="ts">
  import type { SkillSourcePreview } from '#lib/admin/skill-sources/domain/sync-schemas.js';

  let { diff, summaryOnly = false }: { diff: SkillSourcePreview['diff']; summaryOnly?: boolean } = $props();
</script>

<div class="diff">
  {@render group('Added', diff.added)}
  {@render group('Changed', diff.changed)}
  {@render group('Removed', diff.removed)}
</div>

{#snippet group(label: string, names: readonly string[])}
  <div>
    <strong>{label} ({names.length})</strong>
    {#if !summaryOnly && names.length}
      <ul>
        {#each names as name (name)}
          <li>{name}</li>
        {/each}
      </ul>
    {/if}
  </div>
{/snippet}

<style>
  .diff { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 8rem), 1fr)); gap: .75rem; margin-block: .75rem; font-size: .875rem; }
  ul { margin-block: .25rem 0; padding-inline-start: 1.25rem; overflow-wrap: anywhere; }
</style>
