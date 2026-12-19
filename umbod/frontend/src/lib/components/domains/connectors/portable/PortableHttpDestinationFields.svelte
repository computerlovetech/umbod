<script lang="ts">
  import { httpsOriginMessage, type HttpAuthenticationType, type HttpRequirements } from '#lib/portable-http.js';
  import ConfigurationField from '#lib/components/primitives/fields/ConfigurationField.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import { httpAuthenticationLabels, httpRequirementLabels } from './portable-setup-presentation.js';

  let { id, allowed, requirement, origin, originInvalid, authenticationType, authenticationInvalid = false, disabled, changeOrigin, changeAuthentication }: {
    id: string;
    requirement: HttpRequirements['authentication'];
    allowed: readonly HttpAuthenticationType[];
    origin: string;
    originInvalid: boolean;
    authenticationType: string;
    authenticationInvalid?: boolean;
    disabled: boolean;
    changeOrigin: (value: string) => void;
    changeAuthentication: (value: string) => void;
  } = $props();

  function inputOrigin(event: Event): void {
    if (event.currentTarget instanceof HTMLInputElement) changeOrigin(event.currentTarget.value);
  }
</script>

<ConfigurationField id={`${id}-origin`} name="origin" label="HTTPS origin"
  type="url" autocomplete="off" readonly={disabled} value={origin}
  invalid={originInvalid} helperText={originInvalid ? httpsOriginMessage : undefined}
  oninput={inputOrigin} />
{#if authenticationType !== 'header_token'}
  <Select id={`${id}-type`} label={requirement && requirement !== 'unspecified' ? `Authentication type (required: ${httpRequirementLabels[requirement]})` : 'Authentication type'} value={authenticationType}
    options={allowed.map((value) => ({ value, label: httpAuthenticationLabels[value] }))} {disabled} invalid={authenticationInvalid}
    describedBy={authenticationInvalid ? `${id}-type-error` : undefined} onchange={changeAuthentication} />
  {#if authenticationInvalid}
    <p id={`${id}-type-error`}>Choose a compatible authentication type.</p>
  {/if}
{/if}
