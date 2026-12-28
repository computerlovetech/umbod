<script lang="ts">
  import type { CatalogueCapability } from '#lib/dashboard/domain/schemas.js';
  import Disclosure from '#lib/components/primitives/disclosure/Disclosure.svelte';
  import CatalogueToolCard from './CatalogueToolCard.svelte';
  import { TechnicalDetails } from './connector-view.svelte.js';
  import ToolDescription from '#lib/components/domains/tools/ToolDescription.svelte';

  let { capabilities }: { capabilities: CatalogueCapability[] } = $props();

  function label(item: CatalogueCapability): string {
    const name = (item.kind === 'tool' ? item.key : item.name).replace(/[_-]+/g, ' ').trim();
    return name.charAt(0).toUpperCase() + name.slice(1);
  }
  const technical = new TechnicalDetails();
  const groups = ['Tools', 'Prompts', 'Resources'];
  function group(item: CatalogueCapability): string {
    return item.kind === 'tool' ? 'Tools' : item.kind === 'prompt' ? 'Prompts' : 'Resources';
  }
</script>

{#each groups as title (title)}
  {@const items = capabilities.filter((item) => group(item) === title)}
  {#if items.length}
    <details open>
      <summary>{title}</summary>
      <ul>
        {#each items as item (item.kind + ':' + item.key)}
          <li>
            <span>{label(item)}</span>
            {#if item.description.trim()}<div><ToolDescription description={item.description} /></div>{/if}
          </li>
        {/each}
      </ul>
      {#if title === 'Tools'}
        <div class="technical">
          <Disclosure onOpenChange={technical.setExpanded} --disclosure-trigger-width="fit-content">
            {#snippet label()}Technical details{/snippet}
            {#if technical.expanded}
              {#each items as item (item.key)}
                {#if item.kind === 'tool'}<CatalogueToolCard capability={item} />{/if}
              {/each}
            {/if}
          </Disclosure>
        </div>
      {/if}
    </details>
  {/if}
{/each}
{#if !capabilities.length}<p>No actions are listed right now.</p>{/if}

<style>
  details { margin-top: 1.8rem; }
  summary { cursor: pointer; font-weight: 600; }
  ul { background: var(--admin-soft); border-radius: var(--admin-radius); padding: 0 1rem; margin: .85rem 0 0; }
  li { display: grid; grid-template-columns: 1fr 2fr; gap: 1rem; align-items: baseline; padding: .8rem 0; font-size: .88rem; overflow-wrap: anywhere; }
  li + li { border-top: 1px solid var(--admin-border); }
  .technical { margin-top: .75rem; font-size: .85rem; }
  div, p { color: var(--admin-muted); }
  @media (max-width: 600px) { li { grid-template-columns: 1fr; gap: .25rem; } }
</style>
