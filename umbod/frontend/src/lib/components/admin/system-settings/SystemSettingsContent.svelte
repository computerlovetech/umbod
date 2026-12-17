<script lang="ts">
  import { beforeNavigate } from '$app/navigation';
  import { onMount, untrack } from 'svelte';
  import type { InternalProviders } from '#lib/admin/tool-exposure.js';
  import { InternalProvidersState } from './internal-providers-state.svelte';
  import ToolExposureEditor from '../tool-exposure/ToolExposureEditor.svelte';
  import type { GroupCatalogue } from '#lib/admin/groups/port.js';
  import type { ProviderGroupMappingsAdministration } from '#lib/admin/system-settings/provider-group-mappings-port.js';
  import type { FilesystemSettingsAdministration } from '#lib/admin/system-settings/filesystem-settings-port.js';
  import type { PortableConnectorSettingsAdministration } from '#lib/admin/system-settings/portable-connector-settings-port.js';
  import type { ConfigurationPort } from '#lib/agent-behaviour/api.js';
  import { ConfigurationState } from '#lib/agent-behaviour/state/configuration-state.svelte.js';
  import type { IdentityGroupDirectory } from '#lib/identity-directory/port.js';
  import ConfigurationEditor from '../agent-behaviour/ConfigurationEditor.svelte';
  import ProviderGroupMappingsEditor from './ProviderGroupMappingsEditor.svelte';
  import SystemSettingsWorkspace from './SystemSettingsWorkspace.svelte';
  import { FilesystemSettingsState } from './filesystem-settings-state.svelte';
  import { PortableConnectorSettingsState } from './portable-connector-settings-state.svelte';
  import { ProviderGroupMappingsState } from './provider-group-mappings-state.svelte';

  let { query, internalProviders, filesystemSettings, portableConnectorSettings, providerGroupMappings, groups, groupDirectory, diagnosticsConfiguration }: {
    query: Pick<URLSearchParams, 'get'>;
    internalProviders: InternalProviders;
    filesystemSettings: FilesystemSettingsAdministration;
    portableConnectorSettings: PortableConnectorSettingsAdministration;
    providerGroupMappings: ProviderGroupMappingsAdministration;
    groups: Pick<GroupCatalogue, 'list'>;
    groupDirectory: IdentityGroupDirectory;
    diagnosticsConfiguration: ConfigurationPort;
  } = $props();

  const exposure = new InternalProvidersState(untrack(() => internalProviders));
  const filesystem = new FilesystemSettingsState(untrack(() => filesystemSettings));
  const portableConnectors = new PortableConnectorSettingsState(untrack(() => portableConnectorSettings));
  const mappings = untrack(() => new ProviderGroupMappingsState(providerGroupMappings, groups));
  const configuration = new ConfigurationState(untrack(() => diagnosticsConfiguration));
  const section = $derived.by(() => {
    const requested = query.get('section');
    return requested === 'tool-exposure' || requested === 'agent-diagnostics' || requested === 'provider-group-mappings' || requested === 'portable-connectors'
      ? requested
      : 'filesystem';
  });
  let diagnosticsStarted = false;

  $effect(() => {
    if (section !== 'agent-diagnostics' || diagnosticsStarted) return;
    diagnosticsStarted = true;
    untrack(() => { void configuration.load(); });
  });

  $effect(() => {
    if (section === 'provider-group-mappings') {
      untrack(mappings.start);
      return mappings.dispose;
    }
    if (section === 'portable-connectors') untrack(() => { void portableConnectors.load(); });
  });

  $effect(() => {
    if (section !== 'tool-exposure' || !filesystem.canNavigateToProtectedSettings) return;
    untrack(() => { void exposure.load(); });
    return exposure.dispose;
  });

  beforeNavigate(({ from, to, type, willUnload, shallow, cancel }): void => {
    if (shallow) return;
    if (mappings.saving) {
      cancel();
      return;
    }
    if (!willUnload && from?.route.id && from.route.id === to?.route.id) return;
    if (!configuration.dirty && !portableConnectors.dirty && !filesystem.dirty) return;
    const message = portableConnectors.dirty || filesystem.dirty
      ? 'Leave System settings and lose your unsaved changes?'
      : 'Leave System settings and lose your unsaved reporting changes?';
    if (type === 'leave' || !window.confirm(message)) cancel();
  });

  onMount(() => {
    void filesystem.load();
    return (): void => {
      filesystem.dispose();
      portableConnectors.dispose();
      configuration.dispose();
    };
  });
</script>

{#if section === 'tool-exposure' && exposure.editor && filesystem.canNavigateToProtectedSettings}
  {@const { provider, adapter } = exposure.editor}
  <ToolExposureEditor targetName={provider.display_name} {adapter} modes={provider.modes}
    groups={provider.group_overrides ? groups : undefined} handleAccessLoss={exposure.handleAccessLoss} close={exposure.close} />
{/if}

<SystemSettingsWorkspace {exposure} state={filesystem} {portableConnectors} {section} diagnosticsAllowed={configuration.allowed}>
  {#snippet providerMappings(header)}
    <ProviderGroupMappingsEditor state={mappings} {groupDirectory} {header} />
  {/snippet}
  {#snippet diagnostics()}
    {#if configuration.allowed}
      <ConfigurationEditor state={configuration} section="reporting" />
    {:else}
      <p class="admin-message admin-message--error" role="alert">Administration access is no longer available. Reload or sign in again.</p>
    {/if}
  {/snippet}
</SystemSettingsWorkspace>
