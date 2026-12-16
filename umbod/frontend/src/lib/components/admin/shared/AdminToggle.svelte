<script lang="ts">
  import Button from '#lib/components/primitives/buttons/Button.svelte';

  let {
    checked,
    ariaLabel,
    ariaDescribedBy,
    disabled = false,
    inputName,
    inputValue,
    onchange,
    submit = false
  }: {
    checked: boolean;
    ariaLabel: string;
    ariaDescribedBy?: string;
    disabled?: boolean;
    inputName?: string;
    inputValue?: string;
    onchange?: (event: Event) => void;
    submit?: boolean;
  } = $props();
</script>

{#if submit}
  <Button variant="unstyled" type="submit" class="admin-submit-toggle" role="switch" aria-checked={checked} aria-label={ariaLabel} aria-describedby={ariaDescribedBy} {disabled}>
    <span class="track" aria-hidden="true"><span class="thumb"></span></span>
  </Button>
{:else}
  <label class="toggle" class:disabled>
    <input type="checkbox" aria-label={ariaLabel} aria-describedby={ariaDescribedBy} name={inputName} value={inputValue} {checked} {disabled} {onchange} />
    <span class="track" aria-hidden="true"><span class="thumb"></span></span>
  </label>
{/if}

<style>
  :global(.admin-submit-toggle),
  .toggle {
    align-items: center;
    background: transparent;
    border: 0;
    border-radius: 999px;
    cursor: pointer;
    display: inline-flex;
    flex-shrink: 0;
    height: 20px;
    padding: 0;
    position: relative;
    width: 34px;
  }

  input {
    opacity: 0;
    position: absolute;
  }

  .track {
    background: var(--admin-border-strong);
    border-radius: 10px;
    display: block;
    height: 20px;
    inset: 0;
    position: absolute;
    transition: background 0.15s;
    width: 34px;
  }

  .thumb {
    background: var(--admin-panel);
    border-radius: 50%;
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.15);
    height: 16px;
    left: 2px;
    position: absolute;
    top: 2px;
    transition: transform 0.15s;
    width: 16px;
  }

  input:checked + .track,
  :global(.admin-submit-toggle[aria-checked='true']) .track {
    background: var(--admin-accent);
  }

  input:checked + .track .thumb,
  :global(.admin-submit-toggle[aria-checked='true']) .thumb {
    transform: translateX(14px);
  }

  :global(.admin-submit-toggle:focus-visible),
  input:focus-visible + .track {
    outline: 3px solid var(--admin-focus);
    outline-offset: 3px;
  }

  :global(.admin-submit-toggle:disabled),
  .disabled {
    cursor: not-allowed;
    opacity: 0.72;
  }
</style>
