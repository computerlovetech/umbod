<script lang="ts">
  import { type PortableSetupProposal } from './portable-setup-presentation.js';

  let { proposal }: { proposal: PortableSetupProposal } = $props();
</script>

<section aria-label="Agent proposal" class="proposal">
  <p class="eyebrow">Agent proposal{proposal.hasTargets ? ' · service not verified' : ''}</p>
  <h2>{proposal.connectorName}</h2>
  <details>
    <summary>Connector details</summary>
    <dl>
      <div><dt>Connector ID</dt><dd>{proposal.connectorId}</dd></div>
      <div><dt>Active revision</dt><dd>{proposal.revisionId}</dd></div>
    </dl>
  </details>
</section>

<style>
  .proposal {
    min-width: 0;
    overflow-wrap: anywhere;
    padding: .875rem 1rem;
    background: var(--admin-soft);
    border: 1px solid var(--admin-border);
    border-radius: var(--admin-radius-panel);
  }
  .eyebrow, summary { color: var(--admin-muted); font-size: .875rem; }
  .eyebrow, p, h2 { margin: 0; }
  h2 { font-size: .9375rem; font-weight: 650; }
  summary { cursor: pointer; margin-top: .5rem; width: fit-content; }
  dl { display: grid; gap: .25rem .75rem; margin: .5rem 0 0; font-size: .8125rem; }
  dt { color: var(--admin-muted); font-weight: 600; }
  dd { margin: 0; font-family: var(--admin-mono); }
</style>
