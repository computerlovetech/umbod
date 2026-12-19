<script module lang="ts">
  import type { HttpAuthenticationType, HttpRequirements } from '#lib/portable-http.js';

  export type SetupDestination = Readonly<{
    origin: string;
    originInvalid: boolean;
    allowed: readonly HttpAuthenticationType[];
    authenticationType: HttpAuthenticationType;
    authenticationInvalid: boolean;
    destination: string | undefined;
    changeOrigin: (value: string) => void;
    changeAuthentication: (value: string) => void;
  }>;
</script>

<script lang="ts">
  import type { Snippet } from 'svelte';
  import PortableHttpDestinationFields from '#lib/components/domains/connectors/portable/PortableHttpDestinationFields.svelte';
  import { httpAuthenticationLabels } from '#lib/components/domains/connectors/portable/portable-setup-presentation.js';

  let { proposal, target, requirement, children }: {
    proposal: Readonly<{
      target_id: string;
      description: string;
      origin: string;
      authentication_type: HttpAuthenticationType;
      action: 'configure' | 'replace';
    }>;
    target: SetupDestination;
    requirement: HttpRequirements['authentication'];
    children?: Snippet<[string]>;
  } = $props();

  const targetId = $props.id();
</script>

<fieldset>
  <legend>Target: <code>{proposal.target_id}</code></legend>
  <p>{proposal.description}</p>
  <p class="destination">Proposed: <strong>{proposal.origin}</strong> · {httpAuthenticationLabels[proposal.authentication_type]}</p>
  {#if proposal.action === 'replace'}
    <p><strong>Saving will replace this connection.</strong> Any existing token will be discarded, not reused.</p>
  {/if}
  <div class="fields">
    <PortableHttpDestinationFields id={targetId} origin={target.origin} originInvalid={target.originInvalid}
      allowed={target.allowed} {requirement} authenticationType={target.authenticationType} authenticationInvalid={target.authenticationInvalid} disabled={false}
      changeOrigin={target.changeOrigin} changeAuthentication={target.changeAuthentication} />
  </div>
  {#if target.destination}
    <p class="destination">{target.authenticationType === 'none' ? 'Connection destination' : target.authenticationType === 'oauth2' ? 'Access token destination' : `${httpAuthenticationLabels[target.authenticationType]} destination`}: <strong>{target.destination}</strong></p>
  {/if}
  {@render children?.(targetId)}
</fieldset>

<style>
  fieldset, .fields { display: grid; gap: .75rem; min-width: 0; }
  fieldset { margin: 0; padding: 1rem; border: 1px solid var(--admin-border); border-radius: var(--admin-radius-panel); overflow-wrap: anywhere; }
  legend { max-width: 100%; font-weight: 650; }
  p { margin: 0; }
  .fields { align-items: start; }
  .destination { margin: 0; color: var(--admin-muted); font-size: .875rem; overflow-wrap: anywhere; }
  .destination strong { color: var(--admin-ink); }

  @media (min-width: 37rem) {
    .fields { grid-template-columns: minmax(0, 3fr) minmax(0, 2fr); }
  }
</style>
