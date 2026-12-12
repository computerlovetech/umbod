<script lang="ts">
  import { httpAuthenticationLabels, type HttpSetupProposal } from './http-setup-presentation.js';

  let { proposal }: { proposal: HttpSetupProposal } = $props();
</script>

<section aria-label="Agent proposal" class="proposal">
  <p class="eyebrow">Agent proposal · service not verified</p>
  <div class="destination">
    <strong>{proposal.origin}</strong>
    <span class="authentication">{httpAuthenticationLabels[proposal.authentication]}</span>
  </div>
  <div class="identity">
    <h2>{proposal.connectorName}</h2>
    <p>Target: <code>{proposal.target}</code></p>
  </div>
  <p class="purpose">{proposal.purpose}</p>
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
  .eyebrow, .identity p, .purpose, summary { color: var(--admin-muted); font-size: .875rem; }
  .eyebrow, p, h2 { margin: 0; }
  .destination, .identity { display: flex; flex-wrap: wrap; align-items: baseline; gap: .25rem .625rem; }
  .destination { margin: .25rem 0 .625rem; }
  .destination strong { min-width: 0; font-size: clamp(1.125rem, 3vw, 1.375rem); }
  .authentication {
    background: var(--admin-panel);
    border: 1px solid var(--admin-border);
    border-radius: 999px;
    font-size: .75rem;
    padding: .125rem .5rem;
  }
  h2 { font-size: .9375rem; font-weight: 650; }
  summary { cursor: pointer; margin-top: .5rem; width: fit-content; }
  dl { display: grid; gap: .25rem .75rem; margin: .5rem 0 0; font-size: .8125rem; }
  dt { color: var(--admin-muted); font-weight: 600; }
  dd { margin: 0; font-family: var(--admin-mono); }
</style>
