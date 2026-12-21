<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import type { PersonalServerDiscovery } from '#lib/admin/personal-mcp-servers/discovery-administration.js';
  import type { PersonalServerAdministration } from '#lib/admin/personal-mcp-servers/administration.js';
  import type { InstanceConfigurationRoute } from '#lib/admin/instance-configuration-api.js';
  import PersonalServerRegistration from './PersonalServerRegistration.svelte';
  import { PersonalServerFormState } from './personal-server-form-state.svelte';

  import type { PersonalOverview } from '#lib/admin/personal-mcp-servers/domain/setup.js';
  import type { PolicyProposal } from './policy-form.svelte';
  let { connectorId, close, api, configuration, accessLost, lockChanged, reconciliationRequired, saved, loaded, proposal, discovery }: {
    connectorId: string;
    close: () => void;
    api?: PersonalServerAdministration;
    discovery?: PersonalServerDiscovery;
    configuration?: InstanceConfigurationRoute;
    accessLost: () => void;
    lockChanged: (locked: boolean) => void;
    reconciliationRequired: (message: string) => void;
    saved?: (result: PersonalOverview) => void;
    loaded?: (result: PersonalOverview) => void;
    proposal?: PolicyProposal;
  } = $props();
  const dependencies = untrack(() => {
    const composite = api && configuration && discovery ? null : adminApi();
    return { api: api ?? composite!.personalServers, configuration: configuration ?? composite!.instanceConfiguration, discovery: discovery ?? composite!.personalServerDiscovery };
  });
  const state = new PersonalServerFormState(dependencies.api, dependencies.configuration, untrack(() => connectorId), dependencies.discovery, (result) => { if (saved) saved(result); else close(); }, untrack(() => accessLost), untrack(() => lockChanged), untrack(() => loaded));
  onMount(() => { void state.reload(); return state.dispose; });

  function closeEditor(): void {
    if (state.busy) return;
    if (state.blocked) reconciliationRequired(state.message);
    state.close();
    close();
  }
</script>

<PersonalServerRegistration {state} {proposal} close={closeEditor} reload={state.reload} />
