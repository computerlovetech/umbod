<script lang="ts">
  let { consequences }: { consequences: readonly string[] } = $props();
</script>

<ul>
  {#each consequences as consequence, index (index)}
    <li><bdi>{consequence}</bdi></li>
  {/each}
</ul>

<style>
  ul { margin: 0; padding-inline-start: 1.25rem; }
  li { margin-top: .5rem; }
  li::marker { color: var(--admin-danger); }
</style>
