<script lang="ts">
  import '#lib/styles/buttons.css';
  import SetupWizardFrame from './SetupWizardFrame.svelte';
  import { browserAssistants, type BrowserInstallationWizardState } from './browser-installation-wizard-state.svelte';

  type Props = {
    installerBaseUrl: string;
    mcpEndpointUrl: string;
    wizard: BrowserInstallationWizardState;
  };

  let { installerBaseUrl, mcpEndpointUrl, wizard }: Props = $props();
  const choiceName = $props.id();
</script>

<SetupWizardFrame label="Browser setup guide" railLabel="Browser setup steps" steps={wizard.steps} step={wizard.step}
  stepNumber={wizard.stepNumber} summary={wizard.summary} goTo={wizard.goTo} canOpen={wizard.canOpen}
  back={wizard.step.id === 'install' ? wizard.back : undefined}
  advance={wizard.step.id === 'assistant' ? wizard.continue : undefined} canContinue={wizard.canOpen('install')}>
  {#if wizard.step.id === 'assistant'}
    <fieldset class="choices">
      <legend class="visually-hidden">Assistant</legend>
      {#each browserAssistants as assistant (assistant.id)}
        <label class="choice">
          <img src={assistant.icon} alt="" width="24" height="24" />
          <strong>{assistant.label}</strong>
          <input type="radio" name={choiceName} value={assistant.id}
            checked={wizard.assistant?.id === assistant.id} onchange={() => wizard.select(assistant)} />
        </label>
      {/each}
    </fieldset>
  {:else if wizard.assistant}
    {@const assistant = wizard.assistant}
    <article>
      <h3><span class="app-icon"><img src={assistant.icon} alt="" width="18" height="18" /></span>{assistant.label}</h3>
      <a class="admin-shared-button admin-shared-button--primary" href="{installerBaseUrl}/browser/{assistant.artifact}" rel="external" download>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.5v11m-4-4 4 4 4-4m-11 5v4h14v-4" /></svg>
        {assistant.downloadLabel}
      </a>
      {#if assistant.id === 'claude'}
        {@render claudeSteps()}
      {:else}
        {@render chatGptSteps()}
      {/if}
    </article>
  {/if}
</SetupWizardFrame>

{#snippet claudeSteps()}
  <ol>
    <li><span>Open <strong>Plugins → Add → Upload plugin</strong> in Claude.</span></li>
    <li><span>Upload the ZIP, then connect <strong>Umbod</strong> from the plugin’s <strong>Connectors</strong> section.</span></li>
  </ol>
  <p>Claude skills require code execution.</p>
  <a class="outbound" href="https://claude.ai/plugins/new/upload" target="_blank" rel="noopener noreferrer">Upload in Claude{@render externalIcon()}</a>
{/snippet}

{#snippet chatGptSteps()}
  <ol>
    <li><span>Open <strong>Plugins → Skills → Add → Upload from your computer</strong> in ChatGPT and select the ZIP.</span></li>
    <li><span>Connect Umbod separately: choose <strong>Plugins → + → Add custom MCP server</strong> and use <code>{mcpEndpointUrl}</code>.</span></li>
  </ol>
  <p>Skill uploads and custom MCP servers require an eligible workspace. If you can’t add a server, ask your workspace admin.</p>
  <a class="outbound" href="https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt" target="_blank" rel="noopener noreferrer">ChatGPT MCP setup guide{@render externalIcon()}</a>
{/snippet}

{#snippet externalIcon()}
  <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M13 5h6v6m0-6-9 9m7-1v6H5V7h6" /></svg>
{/snippet}

<style>
  .choices { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; margin: 16px 0 0; padding: 0; border: 0; min-inline-size: 0; }
  .choice { display: flex; align-items: flex-start; gap: 10px; border: 1px solid var(--admin-border); border-radius: var(--admin-radius); padding: 12px; cursor: pointer; }
  .choice:hover { background: var(--admin-hover); }
  .choice:has(:checked) { border-color: var(--admin-accent); background: var(--admin-accent-soft); color: var(--admin-accent-strong); }
  .choice:has(:focus-visible) { outline: 3px solid var(--admin-focus); outline-offset: 3px; }
  .choice input { flex: none; margin: 4px 0 0 auto; accent-color: var(--admin-accent); }
  .choice img { flex: none; object-fit: contain; }
  .visually-hidden { position: absolute; width: 1px; height: 1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
  article { display: flex; flex-direction: column; align-items: flex-start; min-width: 0; margin-top: 20px; border: 1px solid var(--admin-border); border-radius: var(--admin-radius-panel); padding: 16px; }
  h3 { display: flex; align-items: center; gap: 10px; margin: 0 0 12px; font-size: 15px; font-weight: 680; }
  .app-icon { display: grid; place-items: center; flex: none; width: 32px; height: 32px; border-radius: var(--admin-radius); background: var(--admin-sidebar); }
  .app-icon img { object-fit: contain; }
  svg { display: block; width: 17px; height: 17px; fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
  ol { display: grid; gap: 8px; list-style: none; counter-reset: step; margin: 14px 0; padding: 0; font-size: 13px; color: var(--admin-muted); }
  li { counter-increment: step; display: grid; grid-template-columns: 20px 1fr; align-items: baseline; gap: 8px; }
  li::before { content: counter(step); display: inline-grid; place-items: center; width: 20px; height: 20px; border-radius: 50%; background: var(--admin-sidebar); color: var(--admin-muted); font-size: 11px; font-weight: 650; }
  strong { color: var(--admin-ink); font-weight: 650; }
  code { overflow-wrap: anywhere; }
  p { color: var(--admin-muted); font-size: 12px; margin: 0 0 12px; }
  .outbound { display: inline-flex; align-items: center; gap: 5px; margin-top: auto; font-size: 13px; font-weight: 650; color: var(--admin-accent-strong); text-decoration: none; }
  .outbound:hover { text-decoration: underline; }
  .outbound:focus-visible { outline: 3px solid var(--admin-focus); outline-offset: 3px; }
  .outbound svg { width: 13px; height: 13px; }
  @media (max-width: 850px) { .choices { grid-template-columns: 1fr; } }
</style>
