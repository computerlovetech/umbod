<script lang="ts">
  import type { GitHubAppConnectionsState } from '#lib/admin/skill-sources/github-app-connections-state.svelte.js';
  import type {
    EditableSkillSourceField, SkillSourceDraft, SkillSourceIssues, SourceConnection
  } from '#lib/admin/skill-sources/skill-source-state-model.js';
  import Button from '#lib/components/primitives/buttons/Button.svelte';
  import Select from '#lib/components/primitives/selection/Select.svelte';
  import TextField from '#lib/components/shared/TextField.svelte';

  let { draft, issues, disabled, connections, change, changeAccess, onConnection, manageConnections, setup = false }: {
    draft: SkillSourceDraft;
    issues?: SkillSourceIssues;
    disabled: boolean;
    connections: GitHubAppConnectionsState;
    change: (field: EditableSkillSourceField, value: string) => void;
    changeAccess: (access: string) => void;
    onConnection: (connection: SourceConnection) => void;
    manageConnections?: () => void;
    setup?: boolean;
  } = $props();
  const id = $props.id();
  const accessOptions = [
    { value: 'public', label: 'Public' },
    { value: 'github_app', label: 'GitHub App' }
  ] as const;

  function chooseConnection(id: string): void {
    const connection = connections.connection(id);
    if (connection) onConnection(connection);
  }
</script>

{@render textField('name', 'Name', issues?.fields.name)}
{@render textField('repository_url', 'Repository URL', issues?.fields.repository_url, 'https://github.com/owner/repository')}
{@render textField('ref', 'Git ref', issues?.fields.ref)}
{@render textField('directory', 'Directory', issues?.fields.directory)}
{#if !setup}
  <div>
    <Select id={`${id}-access`} label="Access" options={accessOptions} value={draft.access} onchange={changeAccess}
      {disabled} invalid={Boolean(issues?.fields.access)} describedBy={issues?.fields.access ? `${id}-access-error` : undefined} />
    {#if issues?.fields.access}
      <p class="field-error" id={`${id}-access-error`} role="alert">{issues.fields.access}</p>
    {/if}
  </div>
{/if}
{#if !setup && draft.access === 'github_app'}
  {@const issue = issues?.fields.connection_id}
  {@const options = connections.options(draft.repository_url, draft.connection_id)}
  <div {@attach connections.observeInventory}>
    <Select id={`${id}-connection`} label="Connection" {options}
      value={draft.connection_id} onchange={chooseConnection} {disabled}
      invalid={Boolean(issue)} describedBy={`${id}-connection-message`} />
    <div id={`${id}-connection-message`}>
      {#if issue}<p class="field-error" role="alert">{issue}</p>{/if}
      {#if connections.listStatus === 'loading'}
        <p class="field-help" role="status">Loading connections…</p>
      {:else if connections.listStatus === 'failed'}
        <p class="field-help" role="alert">Could not load GitHub App connections.</p>
        <Button variant="secondary" onclick={connections.refresh}>Retry loading connections</Button>
      {:else if draft.connection_id && options.some((option) => option.value === draft.connection_id && option.disabled)}
        <p class="field-help">The saved connection is not in the inventory. Choose another connection to replace it.</p>
      {:else if !options.some((option) => !option.disabled)}
        <p class="field-help">No matching connection.</p>
      {/if}
    </div>
  </div>
  {#if manageConnections}
    <div><Button variant="secondary" data-manage-skill-source-connections onclick={manageConnections}>Manage GitHub App connections</Button></div>
  {/if}
{/if}

{#snippet textField(field: Exclude<EditableSkillSourceField, 'connection_id'>, label: string, message: string | undefined, placeholder?: string)}
  {@const descriptionId = `${id}-${field}-description`}
  <div>
    <TextField id={`${id}-${field}`} {label} {placeholder} value={draft[field]} readonly={setup && draft.access === 'github_app' && field === 'repository_url'} data-skill-source-name={field === 'name' ? '' : undefined} aria-invalid={Boolean(message)} aria-describedby={message ? descriptionId : undefined}
      oninput={(event: Event & { currentTarget: HTMLInputElement }) => change(field, event.currentTarget.value)} />
    {#if message}
      <p class="field-error" id={descriptionId} role="alert">{message}</p>
    {/if}
  </div>
{/snippet}

<style>
  .field-error, .field-help { font-size: .8125rem; margin: .3rem 0 0; }
  .field-error { color: var(--admin-danger-text); }
  .field-help { color: var(--admin-muted); }
</style>
