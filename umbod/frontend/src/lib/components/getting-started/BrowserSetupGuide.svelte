<script lang="ts">
  import '#lib/styles/buttons.css';

  let { installerBaseUrl }: { installerBaseUrl: string } = $props();
  const headingId = $props.id();
</script>

<section aria-labelledby={headingId}>
  <h2 id={headingId}>Set up in your browser</h2>
  <div class="download">
    <span class="archive-icon">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 3.5h8l4 4v13H6zM14 3.5v4h4m-7 1h1m0 2h1m-2 2h1m0 2h1" /></svg>
    </span>
    <div class="archive-details">
      <h3>Umbod Claude plugin</h3>
      <p>ZIP archive</p>
    </div>
    <a class="admin-shared-button admin-shared-button--primary" href="{installerBaseUrl}/claude-code/package.zip" rel="external" download>
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.5v11m-4-4 4 4 4-4m-11 5v4h14v-4" /></svg>
      Download ZIP
    </a>
  </div>

  <article>
    <h3><span class="app-icon"><img src="/icons/anthropic.svg" alt="" width="18" height="18" /></span>Claude</h3>
    <ol>
      <li><span>Open <strong>Plugins</strong> in Claude.</span></li>
      <li><span>Choose <strong>Add → Upload plugin</strong>.</span></li>
      <li><span>Upload the Umbod ZIP and find it under <strong>Your plugins</strong>.</span></li>
    </ol>
    <a class="outbound" href="https://claude.ai/plugins/new/upload" target="_blank" rel="noopener noreferrer">Upload in Claude<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M13 5h6v6m0-6-9 9m7-1v6H5V7h6" /></svg></a>
  </article>
  <p class="note">Claude requires code execution.</p>
</section>

<style>
  h2 { color: var(--admin-ink); font-size: 19px; font-weight: 680; letter-spacing: -.025em; margin: 0 0 12px; }
  .download { display: flex; flex-wrap: wrap; align-items: center; gap: 13px; border: 1px solid var(--admin-border); background: var(--admin-sidebar); border-radius: var(--admin-radius-panel); padding: 16px; }
  .archive-icon, .app-icon { display: grid; place-items: center; flex: none; }
  .archive-icon { width: 44px; height: 44px; border-radius: 10px; border: 1px solid var(--admin-border); background: var(--admin-panel); color: var(--admin-accent-strong); }
  .archive-details { flex: 1 1 180px; }
  h3 { margin: 0; font-size: 15px; font-weight: 680; }
  p { color: var(--admin-muted); font-size: 13px; }
  .download p { margin: 3px 0 0; }
  svg { display: block; width: 21px; height: 21px; fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
  .download a svg { width: 17px; height: 17px; }
  article { margin-top: 14px; display: flex; flex-direction: column; min-width: 0; border: 1px solid var(--admin-border); border-radius: var(--admin-radius-panel); padding: 16px; }
  article h3 { display: flex; align-items: center; gap: 10px; }
  .app-icon { width: 32px; height: 32px; border-radius: var(--admin-radius); background: var(--admin-sidebar); }
  .app-icon img { object-fit: contain; }
  ol { display: grid; gap: 8px; list-style: none; counter-reset: step; margin: 14px 0 16px; padding: 0; font-size: 13px; color: var(--admin-muted); }
  li { counter-increment: step; display: grid; grid-template-columns: 20px 1fr; align-items: baseline; gap: 8px; }
  li::before { content: counter(step); display: inline-grid; place-items: center; width: 20px; height: 20px; border-radius: 50%; background: var(--admin-sidebar); color: var(--admin-muted); font-size: 11px; font-weight: 650; }
  strong { color: var(--admin-ink); font-weight: 650; }
  .outbound { display: inline-flex; align-items: center; align-self: flex-start; gap: 5px; margin-top: auto; font-size: 13px; font-weight: 650; color: var(--admin-accent-strong); text-decoration: none; }
  .outbound:hover { text-decoration: underline; }
  .outbound:focus-visible { outline: 3px solid var(--admin-focus); outline-offset: 3px; }
  .outbound svg { width: 13px; height: 13px; }
  .note { font-size: 12px; margin: 12px 0 0; }
</style>
