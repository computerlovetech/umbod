<script lang="ts">
  import { beforeNavigate } from '$app/navigation';
  import { resolve } from '$app/paths';
  import { onDestroy, onMount } from 'svelte';
  import type { CatalogueGroup } from '#lib/admin/groups/domain/schemas.js';
  import type { AgentTokenMetadata } from '#lib/admin/agent-tokens/domain/schemas.js';
  import type { AgentTokens } from '#lib/admin/agent-tokens/port.js';
  import ButtonLink from '#lib/components/primitives/buttons/ButtonLink.svelte';
  import { adminApi } from '#lib/admin/infrastructure/admin-api.js';
  import AdminRecordList from '#lib/components/admin/shared/AdminRecordList.svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import DateTimeView from '#lib/components/shared/DateTimeView.svelte';
  import PlusIcon from '#lib/components/shared/PlusIcon.svelte';
  import SubpageContainer from '#lib/components/shared/workspace/SubpageContainer.svelte';
  import AgentTokenDialog from './AgentTokenDialog.svelte';
  import { AgentTokensState } from './agent-tokens-state.svelte.js';

  let { agents, groups, api = adminApi().agentTokens }: {
    agents: readonly AgentTokenMetadata[];
    groups: readonly CatalogueGroup[];
    api?: AgentTokens;
  } = $props();

  function createState(): AgentTokensState {
    return new AgentTokensState(api, agents, groups);
  }

  const state = createState();
  beforeNavigate(({ cancel, type, shallow }): void => {
    if (shallow) return;
    if (state.pending || (state.dirty && (type === 'leave' || !window.confirm('Discard unsaved agent changes?')))) cancel();
  });
  onMount(state.observeExpiry);
  onDestroy(state.dispose);
</script>

<SubpageContainer title="Agents" headingLevel={2}>
  {#snippet actions()}
    <Button disabled={state.pending} onclick={state.openCreate}><PlusIcon />Create agent</Button>
  {/snippet}
  {#if state.error && state.dialog.kind === 'closed'}<p class="admin-message admin-message--error" role="alert">{state.error}</p>{/if}
  <AdminRecordList items={state.agents} keyOf={(agent: AgentTokenMetadata) => agent.agent_id} --record-actions-width="min(20rem, 42%)" label="Agents" recordHeading="Agent" detailHeading="Expiration" emptyMessage="No agents yet.">
    {#snippet identity(agent: AgentTokenMetadata)}
      <div class="token-identity">
        <span class="token-icon" aria-hidden="true">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" focusable="false">
            <path d="M15.5 3a5.5 5.5 0 0 0-5.18 7.35L3 17.67V21h4v-3h3v-3l2.65-2.65A5.5 5.5 0 1 0 15.5 3Z" />
            <circle cx="16" cy="8" r="1" />
          </svg>
        </span>
        <div class="token-label">
          <h3>{agent.display_name}</h3>
          <div class="metadata">{agent.memberships.length ? state.groupLabels(agent) : 'No groups'}</div>
          {#each state.staleGroups(agent) as stale (stale.group_id)}
            <div class="blocked">Access blocked · Stale group: {stale.group_id} ({stale.instance_id})</div>
          {/each}
          <div class="metadata">Agent ID: <code>{agent.agent_id}</code></div>
        </div>
      </div>
    {/snippet}
    {#snippet detail(agent: AgentTokenMetadata)}
      {@const status = state.statusOf(agent)}
      <div class="metadata">
        <span class={['status', { active: status === 'active' }]}>{status}</span>
        {#if agent.expires_at === null}<div>Never expires</div>{:else}<div>Expires <DateTimeView value={agent.expires_at} /></div>{/if}
      </div>
    {/snippet}
    {#snippet actions(agent: AgentTokenMetadata)}
      <Button variant="secondary" size="compact" disabled={state.pending} onclick={() => state.openEdit(agent)}>Edit</Button>
      <ButtonLink variant="secondary" size="compact" class="agent-permissions-link" href={resolve(`admin/access/permissions/connectors?agent=${encodeURIComponent(agent.agent_id)}`)}>Manage permissions</ButtonLink>
      {#if !state.staleGroups(agent).length}
        <Button variant="secondary" size="compact" iconOnly disabled={state.pending} aria-label={`Rotate token for ${agent.display_name}`} tooltip="Rotate token" onclick={() => state.openRotate(agent)}>
          <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M20 4v5h-5M4 20v-5h5M5 9a7.5 7.5 0 0 1 12.6-3L20 9M4 15l2.4 3A7.5 7.5 0 0 0 19 15" /></svg>
        </Button>
      {/if}
      {#if state.canDelete(agent)}
        <Button variant="danger" size="compact" iconOnly disabled={state.pending} aria-label={`Delete token for ${agent.display_name}`} tooltip="Delete token" onclick={() => state.openDelete(agent)}>
          <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M9 6V4h6v2M5 6l1 14h12l1-14M10 10v6M14 10v6" /></svg>
        </Button>
      {:else}
        <Button variant="danger" size="compact" iconOnly disabled={state.pending} aria-label={`Revoke token for ${agent.display_name}`} tooltip="Revoke token" onclick={() => state.openRevoke(agent)}>
          <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><circle cx="12" cy="12" r="8" /><path d="m6.5 6.5 11 11" /></svg>
        </Button>
      {/if}
    {/snippet}
  </AdminRecordList>
  {#if state.dialog.kind !== 'closed'}<AgentTokenDialog {state} />{/if}
</SubpageContainer>

<style>
  .blocked { color: var(--admin-danger-text); font-size: 13px; }
  :global(.admin-shared-button.agent-permissions-link) { white-space: normal; text-align: center; }
  .token-identity { align-items: center; display: flex; gap: .75rem; }
  .token-icon { background: var(--admin-soft); border-radius: var(--admin-radius); color: var(--admin-muted); display: grid; flex: none; height: 2.25rem; place-items: center; width: 2.25rem; }
  .token-label { min-width: 0; }
  h3 { font-size: 15px; margin: 0 0 4px; }
  .metadata, p { color: var(--admin-muted); font-size: 13px; }
  .status { display: inline-block; background: var(--admin-soft); border-radius: 999px; padding: .15rem .5rem; margin-bottom: .25rem; font-size: .75rem; font-weight: 650; text-transform: capitalize; }
  .status.active { background: var(--admin-accent-soft); color: var(--admin-accent); }
</style>
