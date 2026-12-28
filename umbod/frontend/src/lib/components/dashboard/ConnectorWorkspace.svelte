<script lang="ts">
  import type { DashboardController } from '#lib/dashboard/state/port.js';
  import type { CatalogueConnector } from '#lib/dashboard/domain/schemas.js';
  import { catalogueConnectorId } from '#lib/dashboard/presentation.js';
  import ConnectorIcon from '#lib/components/domains/connectors/ConnectorIcon.svelte';
  import SegmentedRadio from '#lib/components/shared/SegmentedRadio.svelte';
  import ConnectionCard from '#lib/components/personal-connections/ConnectionCard.svelte';
  import ConnectionActions from '#lib/components/personal-connections/ConnectionActions.svelte';
  import ConnectionStatusBadge from '#lib/components/personal-connections/ConnectionStatusBadge.svelte';
  import { personalAccessStatus } from '#lib/personal-connections/presentation.js';
  import CatalogueCapabilities from './CatalogueCapabilities.svelte';
  import { ConnectorView } from './connector-view.svelte.js';

  let { state }: { state: DashboardController } = $props();
  const view = new ConnectorView(() => state);
  const filters = [{ label: 'All', value: 'all' }, { label: 'Shared', value: 'shared' }, { label: 'Personal', value: 'personal' }];
  const tabs = ['Overview', 'Permissions'];

  function switchTab(event: KeyboardEvent): void {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const index = event.key === 'Home' ? 0 : event.key === 'End' ? 1 : 1 - tabs.indexOf(view.tab);
    view.selectTab(tabs[index]);
    document.getElementById('connector-tab-' + tabs[index])?.focus();
  }
</script>

{#snippet logo(item: CatalogueConnector)}
  {#if item.icon_url}
    <img src={item.icon_url} alt="" referrerpolicy="no-referrer" />
  {:else}
    <ConnectorIcon label={item.display_name} size="medium" />
  {/if}
{/snippet}

<div class="workspace" role="region" aria-label="Your connector workspace">
  {#if state.selectedConnector}
    {@const connector = state.selectedConnector}
    {@const personal = connector.ownership === 'personal'}
    {@const card = personal ? state.personalCard(connector.connector_id) : undefined}
    <button class="back" onclick={view.back}><span aria-hidden="true">←</span> Your connectors</button>
    <div class="hero">
      <div class="tile">{@render logo(connector)}</div>
      <div class="name">
        <h2 tabindex="-1" id="connector-name">{view.displayName(connector)}</h2>
        <p>{personal ? 'Personal' : 'Shared'}{#if connector.capability_description}&nbsp;· {connector.capability_description}{/if}</p>
      </div>
      <div class="status">
        {#if card}
          <ConnectionStatusBadge status={personalAccessStatus(card)} compact />
          <ConnectionActions state={card} onaction={() => view.selectTab('Overview')} />
        {:else if personal}
          {state.personalPhase === 'loading' ? 'Checking access…' : 'Access unavailable'}
        {:else}
          <span class="available">✓ Available</span>
        {/if}
      </div>
    </div>
    <div role="tablist" aria-label="Connector details">
      {#each tabs as tab (tab)}
        <button role="tab" id={'connector-tab-' + tab} aria-selected={view.tab === tab} aria-controls="connector-panel" tabindex={view.tab === tab ? 0 : -1} onclick={() => view.selectTab(tab)} onkeydown={switchTab}>{tab}</button>
      {/each}
    </div>
    <div role="tabpanel" tabindex="0" id="connector-panel" aria-labelledby={'connector-tab-' + view.tab}>
      {#if view.tab === 'Overview'}
        {#if connector.capabilities.length}
          <h3>{personal && !card?.selection.runtime_available ? 'Actions in this app' : 'What your agent can do'}</h3>
          <div class="examples">
            {#each connector.capabilities.slice(0, 3) as item (item.kind + ':' + item.key)}
              <span>{item.description.trim() || item.name.replace(/[_-]+/g, ' ')}</span>
            {/each}
          </div>
        {/if}
        <h3>Connection</h3>
        <div class="connection">
          <div class="summary">{@render logo(connector)} {connector.display_name}</div>
          {#if card}
            <ConnectionCard state={card} embedded />
          {:else if !personal}
            <p>Your organization provides access. No personal sign-in is needed.</p>
          {:else}
            <p>{state.personalPhase === 'loading' ? 'Checking access…' : 'Personal access unavailable'}</p>
          {/if}
        </div>
      {:else}
        <p>These are the actions currently visible to you in {connector.display_name}.</p>
        {#if personal && state.personalPhase === 'loading'}
          <p role="status">Checking personal access…</p>
        {:else if personal && (!card || state.personalPhase !== 'ready')}
          <p role="status">We couldn't verify your personal access.</p>
        {:else if card && !card.selection.runtime_available}
          <p role="status">{personalAccessStatus(card).description}</p>
        {/if}
        <CatalogueCapabilities capabilities={connector.capabilities} />
      {/if}
    </div>
  {:else}
    <div class="toolbar">
      <label>
        <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/></svg>
        <input type="search" aria-label="Filter your connectors" placeholder="Filter your connectors" value={view.query} oninput={(event) => view.search(event.currentTarget.value)} />
      </label>
      <SegmentedRadio accessibleName="Connection type" size="compact" options={filters} value={view.filter} onchange={view.setFilter} />
    </div>
    <h3>Your connectors</h3>
    <ul>
      {#each view.matches as connector (catalogueConnectorId(connector))}
        {@const personal = connector.ownership === 'personal'}
        {@const card = personal ? state.personalCard(connector.connector_id) : undefined}
        {@const status = card && personalAccessStatus(card)}
        <li>
          <button class="row" id={'connector-' + catalogueConnectorId(connector)} onclick={() => view.open(connector)}>
            {@render logo(connector)}
            <span class="name">{view.displayName(connector)}<small>{personal ? 'Personal connection' : 'Shared by your organization'}</small></span>
            {#if status && status.tone !== 'success' && status.tone !== 'pending'}
              <ConnectionStatusBadge {status} compact />
            {:else if personal && !card && state.personalPhase !== 'loading'}
              <small>Access unavailable</small>
            {:else if !personal}
              <span class="arrow" aria-hidden="true">›</span>
            {/if}
          </button>
          {#if card}<ConnectionActions state={card} onaction={() => { void view.open(connector); }} />{/if}
        </li>
      {:else}
        <li role="status">No matching connectors</li>
      {/each}
    </ul>
  {/if}
</div>

<style>
  .workspace { max-width: 52rem; color: var(--admin-ink); overflow-wrap: anywhere; font-size: .92rem; }
  button, input { border: 0; background: none; color: inherit; font: inherit; padding: 0; text-align: left; }
  button { cursor: pointer; }
  .toolbar, label, li, .row, .hero, .summary, .status, .examples, .back { display: flex; align-items: center; gap: .75rem; }
  .toolbar, .examples { flex-wrap: wrap; }
  label, .connection, .examples span, li:hover, .back:hover { background: var(--admin-soft); border-radius: var(--admin-radius); }
  label { flex: 1 1 14rem; padding: 0 .85rem; height: 2.25rem; color: var(--admin-muted); gap: .5rem; }
  label:focus-within { outline: 2px solid var(--admin-focus); }
  input { width: 100%; min-width: 0; outline: none; color: var(--admin-ink); }
  svg { width: 1rem; flex: none; }
  ul { list-style: none; margin: 0 -.65rem; padding: 0; }
  li { position: relative; gap: 0; }
  li + li::before { content: ''; position: absolute; inset: 0 .65rem auto 3.65rem; border-top: 1px solid var(--admin-border); }
  .row { flex: 1; min-width: 0; padding: .8rem .65rem; font-weight: 500; }
  .name { flex: 1; min-width: 0; }
  small, p, .arrow { color: var(--admin-muted); font-weight: 400; }
  small { display: block; margin-top: .2rem; font-size: .82rem; }
  .arrow { font-size: 1.25rem; padding-right: .55rem; }
  img { width: 36px; height: 36px; box-sizing: border-box; object-fit: contain; padding: 4px; }
  h3 { font-size: .95rem; font-weight: 600; margin: 1.6rem 0 .6rem; }
  .back { padding: .35rem .5rem; margin-left: -.5rem; font-size: .85rem; gap: .45rem; }
  .back span { font-size: 1.15rem; }
  .hero { align-items: flex-start; margin: 1rem 0 2rem; gap: 1rem; }
  .tile { display: grid; place-items: center; border: 1px solid var(--admin-border); border-radius: .7rem; width: 3rem; height: 3rem; }
  h2 { font-size: 1.45rem; letter-spacing: -.025em; margin: 0; outline: none; }
  p { line-height: 1.55; margin: .3rem 0 0; }
  .status { font-size: .85rem; min-height: 2rem; }
  .available { color: var(--admin-success-text); }
  [role='tablist'] { display: flex; border-bottom: 1px solid var(--admin-border); }
  [role='tab'] { padding: .65rem .85rem; border-bottom: 2px solid transparent; }
  [aria-selected='true'] { border-color: var(--admin-ink); font-weight: 600; }
  [role='tabpanel'] { padding-top: 1.4rem; }
  [role='tabpanel'] > h3:first-child { margin-top: 0; }
  .examples { gap: .5rem; }
  .examples span { display: -webkit-box; -webkit-line-clamp: 2; line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; padding: .45rem .7rem; font-size: .86rem; line-height: 1.45; }
  .connection { padding: 1rem; }
  .summary { font-weight: 500; }
  .summary img { width: 24px; height: 24px; padding: 1px; }
  @media (max-width: 600px) {
    .hero { flex-wrap: wrap; gap: .65rem; margin-bottom: 1rem; }
    .status { width: 100%; justify-content: space-between; }
    .row { flex-wrap: wrap; gap: .5rem; }
    .row .name { flex-basis: 7rem; }
    .toolbar { align-items: stretch; }
    .toolbar > :global(fieldset) { width: 100%; }
  }
</style>
