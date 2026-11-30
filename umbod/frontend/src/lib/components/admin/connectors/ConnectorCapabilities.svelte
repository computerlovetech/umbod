<script lang="ts">
  import { goto } from '$app/navigation';
  import { untrack, type Snippet } from 'svelte';
  import { useToast } from '#lib/components/feedback/index.js';
  import { connectorCapabilities, connectorCapabilityUrl, parseConnectorCapability, type ConnectorCapability } from '#lib/admin/connector-capabilities.js';

  let { selected, counts, currentUrl, children }: {
    selected: ConnectorCapability;
    counts: Partial<Record<ConnectorCapability, number>>;
    currentUrl: URL;
    children: Snippet<[ConnectorCapability]>;
  } = $props();
  let activeCapability = $state(untrack(() => selected));

  const toast = useToast();

  const labels: Record<ConnectorCapability, string> = {
    tools: 'Tools',
    prompts: 'Prompts',
    resources: 'Resources'
  };

  async function navigate(event: MouseEvent, capability: ConnectorCapability): Promise<void> {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (capability === activeCapability) return;
    try {
      await goto(connectorCapabilityUrl(currentUrl, capability), { shallow: true, state: {} });
      activeCapability = capability;
    } catch {
      toast.error('Could not change connector capability');
    }
  }

  function handlePopstate(): void {
    activeCapability = parseConnectorCapability(new URL(window.location.href).searchParams.get('capability'));
  }
</script>

<svelte:window onpopstate={handlePopstate} />

<section class="capabilities" aria-labelledby="connector-capabilities-heading">
  <h3 id="connector-capabilities-heading">Capabilities</h3>
  <nav aria-label="Connector capabilities">
    {#each connectorCapabilities as capability (capability)}
      <a
        class:active={activeCapability === capability}
        href={connectorCapabilityUrl(currentUrl, capability).toString()}
        aria-current={activeCapability === capability ? 'page' : undefined}
        onclick={(event) => navigate(event, capability)}
      >
        <span>{labels[capability]}</span>
        {#if counts[capability] !== undefined}<strong>{counts[capability]}</strong>{/if}
      </a>
    {/each}
  </nav>
  <div class="catalog">
    {@render children(activeCapability)}
  </div>
</section>

<style>
  .capabilities { border-top: 1px solid var(--admin-border); margin-top: 1.5rem; min-width: 0; padding-top: 1.25rem; }
  h3 { color: var(--admin-ink); font-size: 1rem; margin: 0 0 0.875rem; }
  nav { border-bottom: 1px solid var(--admin-border); display: flex; flex-wrap: wrap; gap: 0.25rem; }
  a { align-items: center; border: 1px solid transparent; border-bottom-width: 3px; border-radius: 7px 7px 0 0; color: var(--admin-muted); display: flex; flex: 0 0 auto; font-size: 0.875rem; font-weight: 650; gap: 0.45rem; margin-bottom: -1px; padding: 0.65rem 0.8rem; text-decoration: none; }
  a:hover { background: var(--admin-sidebar); color: var(--admin-ink); }
  a:focus-visible { outline: 3px solid var(--admin-focus); outline-offset: -3px; }
  a.active { background: var(--admin-accent-soft); border-color: var(--admin-accent-border); border-bottom-color: var(--admin-accent); color: var(--admin-ink); font-weight: 750; }
  strong { background: var(--admin-sidebar); border: 1px solid var(--admin-border); border-radius: 999px; color: inherit; font-size: 0.7rem; min-width: 1.45rem; padding: 0.08rem 0.35rem; text-align: center; }
  a.active strong { background: var(--admin-panel); border-color: var(--admin-accent-border); color: var(--admin-accent); }
  .catalog { margin-top: 1rem; min-width: 0; }
</style>
