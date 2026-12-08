<script lang="ts">
  import { goto } from '$app/navigation';
  import type { ResolvedPathname } from '$app/types';
  import { untrack, type Snippet } from 'svelte';
  import { useToast } from '#lib/components/feedback/index.js';
  import { connectorCapabilities, connectorCapabilityUrl, parseConnectorCapability, type ConnectorCapability } from '#lib/admin/connector-capabilities.js';
  import { connectorWorkspacePath, resolveConnectorWorkspaceLocation } from '#lib/admin/unified-connectors.js';
  import { ConnectorCapabilitySelection } from './connector-capability-selection.svelte.js';

  let { selected, counts, currentUrl, children }: {
    selected: ConnectorCapability;
    counts: Partial<Record<ConnectorCapability, number | string>>;
    currentUrl?: URL;
    children: Snippet<[ConnectorCapability]>;
  } = $props();

  const selection = new ConnectorCapabilitySelection(untrack(() => selected));
  const id = $props.id();
  const toast = useToast();
  const path = $derived(currentUrl && connectorWorkspacePath(currentUrl));

  const labels: Record<ConnectorCapability, string> = {
    tools: 'Tools',
    prompts: 'Prompts',
    resources: 'Resources'
  };

  async function navigate(event: MouseEvent, capability: ConnectorCapability, href: ResolvedPathname): Promise<void> {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (capability === selection.active) return;
    try {
      await goto(href, { shallow: true, state: {} });
      selection.select(capability);
    } catch {
      toast.error('Could not change connector capability');
    }
  }

  function handlePopstate(): void {
    if (!currentUrl) return;
    selection.select(parseConnectorCapability(new URL(window.location.href).searchParams.get('capability')));
  }

  function moveTab(event: KeyboardEvent): void {
    const next = selection.move(event.key);
    if (!next) return;
    event.preventDefault();
    document.getElementById(`${id}-${next}`)?.focus();
  }
</script>

<svelte:window onpopstate={handlePopstate} />

{#snippet label(capability: ConnectorCapability)}
  <span>{labels[capability]}</span>
  {#if counts[capability] !== undefined}<strong>{counts[capability]}</strong>{/if}
{/snippet}

{#if currentUrl && path}
  <section class="capabilities" aria-labelledby={`${id}-heading`}>
    <h3 id={`${id}-heading`}>Capabilities</h3>
    <nav aria-label="Connector capabilities">
      {#each connectorCapabilities as capability (capability)}
        {@const href = resolveConnectorWorkspaceLocation(path, connectorCapabilityUrl(currentUrl, capability))}
        <a
          class={{ active: selection.active === capability }}
          {href}
          aria-current={selection.active === capability ? 'page' : undefined}
          onclick={(event) => navigate(event, capability, href)}
        >{@render label(capability)}</a>
      {/each}
    </nav>
    <div class="catalog">{@render children(selection.active)}</div>
  </section>
{:else}
  <div class="local">
    <div role="tablist" aria-label="Connector capabilities">
      {#each connectorCapabilities as capability (capability)}
        <button type="button" role="tab" id={`${id}-${capability}`}
          class={{ active: selection.active === capability }}
          aria-controls={`${id}-panel-${capability}`}
          aria-selected={selection.active === capability} tabindex={selection.active === capability ? 0 : -1}
          onclick={() => selection.select(capability)} onkeydown={moveTab}
        >{@render label(capability)}</button>
      {/each}
    </div>
    {#each connectorCapabilities as capability (capability)}
      <div class="catalog" role="tabpanel" id={`${id}-panel-${capability}`}
        aria-labelledby={`${id}-${capability}`} tabindex="0" hidden={selection.active !== capability}>
        {#if selection.active === capability}{@render children(capability)}{/if}
      </div>
    {/each}
  </div>
{/if}

<style>
  .capabilities { border-top: 1px solid var(--admin-border); margin-top: 1.5rem; min-width: 0; padding-top: 1.25rem; }
  h3 { color: var(--admin-ink); font-size: 1rem; margin: 0 0 0.875rem; }
  .local { margin-top: 1rem; min-width: 0; }
  nav, [role='tablist'] { border-bottom: 1px solid var(--admin-border); display: flex; flex-wrap: wrap; gap: 0.25rem; }
  a, button { align-items: center; border: 1px solid transparent; border-bottom-width: 3px; border-radius: 7px 7px 0 0; color: var(--admin-muted); display: flex; flex: 0 0 auto; font-size: 0.875rem; font-weight: 650; gap: 0.45rem; margin-bottom: -1px; padding: 0.65rem 0.8rem; text-decoration: none; }
  button { background: transparent; cursor: pointer; font-family: inherit; }
  a:hover, button:hover { background: var(--admin-sidebar); color: var(--admin-ink); }
  a:focus-visible, button:focus-visible { outline: 3px solid var(--admin-focus); outline-offset: -3px; }
  .active { background: var(--admin-accent-soft); border-color: var(--admin-accent-border); border-bottom-color: var(--admin-accent); color: var(--admin-ink); font-weight: 750; }
  strong { background: var(--admin-sidebar); border: 1px solid var(--admin-border); border-radius: 999px; color: inherit; font-size: 0.7rem; min-width: 1.45rem; padding: 0.08rem 0.35rem; text-align: center; }
  .active strong { background: var(--admin-panel); border-color: var(--admin-accent-border); color: var(--admin-accent); }
  .catalog { margin-top: 1rem; min-width: 0; }
</style>
