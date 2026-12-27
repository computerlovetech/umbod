<script lang="ts">
  import { beforeNavigate } from '$app/navigation';
  import { onMount, untrack } from 'svelte';
  import type { GroupCatalogue } from '#lib/admin/groups/port.js';
  import type { ProviderGroupMappingsAdministration } from '#lib/admin/system-settings/provider-group-mappings-port.js';
  import type { BooleanSettingAdministration, FilesystemSettingsAdministration } from '#lib/admin/system-settings/boolean-setting-port.js';
  import type { ConfigurationPort } from '#lib/agent-behaviour/api.js';
  import { ConfigurationState } from '#lib/agent-behaviour/state/configuration-state.svelte.js';
  import type { IdentityGroupDirectory } from '#lib/identity-directory/port.js';
  import ConfigurationEditor from '../agent-behaviour/ConfigurationEditor.svelte';
  import ProviderGroupMappingsEditor from './ProviderGroupMappingsEditor.svelte';
  import SystemSettingsWorkspace from './SystemSettingsWorkspace.svelte';
  import { FilesystemSettingsState } from './filesystem-settings-state.svelte';
  import { SdkConnectorSettingsState } from './sdk-connector-settings-state.svelte';
  import { ProviderGroupMappingsState } from './provider-group-mappings-state.svelte';

  let { query, filesystemSettings, sdkConnectorSettings, providerGroupMappings, groups, groupDirectory, diagnosticsConfiguration }: {
    query: Pick<URLSearchParams, 'get'>;
    filesystemSettings: FilesystemSettingsAdministration;
    sdkConnectorSettings: BooleanSettingAdministration;
    providerGroupMappings: ProviderGroupMappingsAdministration;
    groups: Pick<GroupCatalogue, 'list'>;
    groupDirectory: IdentityGroupDirectory;
    diagnosticsConfiguration: ConfigurationPort;
  } = $props();

  const filesystem = new FilesystemSettingsState(untrack(() => filesystemSettings));
  const sdkConnectors = new SdkConnectorSettingsState(untrack(() => sdkConnectorSettings));
  const mappings = untrack(() => new ProviderGroupMappingsState(providerGroupMappings, groups));
  const configuration = new ConfigurationState(untrack(() => diagnosticsConfiguration));
  const section = $derived.by(() => {
    const requested = query.get('section');
    return requested === 'agent-diagnostics' || requested === 'provider-group-mappings' || requested === 'sdk-connectors'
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
    if (section === 'sdk-connectors') untrack(() => { void sdkConnectors.load(); });
  });

  beforeNavigate(({ from, to, type, willUnload, shallow, cancel }): void => {
    if (shallow) return;
    if (mappings.saving) {
      cancel();
      return;
    }
    if (!willUnload && from?.route.id && from.route.id === to?.route.id) return;
    if (!configuration.dirty && !sdkConnectors.dirty && !filesystem.dirty) return;
    const message = sdkConnectors.dirty || filesystem.dirty
      ? 'Leave System settings and lose your unsaved changes?'
      : 'Leave System settings and lose your unsaved reporting changes?';
    if (type === 'leave' || !window.confirm(message)) cancel();
  });

  onMount(() => {
    void filesystem.load();
    return (): void => {
      filesystem.dispose();
      sdkConnectors.dispose();
      configuration.dispose();
    };
  });
</script>

<SystemSettingsWorkspace state={filesystem} {sdkConnectors} {section} diagnosticsAllowed={configuration.allowed}>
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
