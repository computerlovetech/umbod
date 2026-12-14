<script lang="ts">
  import { httpsOriginMessage } from '#lib/admin/portable-connectors/domain/http-authentication.js';
  import AdminConfigurationField from '#lib/components/admin/shared/AdminConfigurationField.svelte';
  import Select from '#lib/components/admin/shared/Select.svelte';
  import { httpAuthenticationOptions } from './http-setup-presentation.js';

  let { id, origin, originInvalid, authenticationType, authenticationInvalid = false, disabled, changeOrigin, changeAuthentication }: {
    id: string;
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

<AdminConfigurationField id={`${id}-origin`} name="origin" label="HTTPS origin"
  type="url" autocomplete="off" readonly={disabled} value={origin}
  invalid={originInvalid} helperText={originInvalid ? httpsOriginMessage : undefined}
  oninput={inputOrigin} />
{#if authenticationType !== 'header_token'}
  <Select id={`${id}-type`} label="Authentication type" value={authenticationType}
    options={httpAuthenticationOptions} {disabled} invalid={authenticationInvalid}
    describedBy={authenticationInvalid ? `${id}-type-error` : undefined} onchange={changeAuthentication} />
  {#if authenticationInvalid}
    <p id={`${id}-type-error`}>Choose no authentication or bearer token.</p>
  {/if}
{/if}
