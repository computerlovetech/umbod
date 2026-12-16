<script lang="ts" generics="StepId extends string">
  import { tick, type Snippet } from 'svelte';
  import Button from '#lib/components/primitives/buttons/Button.svelte';

  type Step = { id: StepId; label: string; heading: string };
  type Props = {
    label: string;
    railLabel: string;
    steps: readonly Step[];
    step: Pick<Step, 'id' | 'heading'>;
    stepNumber: number;
    summary: Readonly<Partial<Record<StepId, string>>>;
    goTo: (id: StepId) => void;
    canOpen?: (id: StepId) => boolean;
    back?: () => void;
    advance?: () => void;
    canContinue?: boolean;
    children: Snippet;
  };

  let { label, railLabel, steps, step, stepNumber, summary, goTo, canOpen, back, advance, canContinue = true, children }: Props = $props();
  const headingId = $props.id();

  async function navigate(transition: () => void): Promise<void> {
    transition();
    await tick();
    document.getElementById(headingId)?.focus();
  }
</script>

<section aria-label={label} class="wizard">
  <nav class="rail" aria-label={railLabel} style:--step-total={steps.length}>
    {#each steps as item, index (item.id)}
      <Button variant="unstyled" type="button" aria-current={step.id === item.id ? 'step' : undefined}
        disabled={canOpen?.(item.id) === false} onclick={() => navigate(() => goTo(item.id))}>
        <span class={['number', { current: step.id === item.id }]} aria-hidden="true">{index + 1}</span>
        <span>{item.label}{#if summary[item.id]}<small>{summary[item.id]}</small>{/if}</span>
      </Button>
    {/each}
  </nav>

  <div class="step-body">
    <p class="step-count">Step {stepNumber} of {steps.length}</p>
    <h2 id={headingId} tabindex="-1">{step.heading}</h2>
    {@render children()}

    <div class="actions">
      {#if back}
        {@const previous = back}
        <Button variant="secondary" onclick={() => navigate(previous)}>Back</Button>
      {/if}
      {#if advance}
        {@const next = advance}
        <Button class="continue" disabled={!canContinue} onclick={() => navigate(next)}>Continue</Button>
      {/if}
    </div>
  </div>
</section>

<style>
  .wizard { max-width: 960px; display: grid; grid-template-columns: 210px minmax(0, 1fr); border: 1px solid var(--admin-border); border-radius: var(--admin-radius-panel); }
  .rail { background: var(--admin-sidebar); padding: 20px 12px; border-right: 1px solid var(--admin-border); border-radius: var(--admin-radius-panel) 0 0 var(--admin-radius-panel); }
  .rail > :global(button) { border: 0; border-radius: var(--admin-radius); background: transparent; color: var(--admin-ink); cursor: pointer; display: flex; align-items: center; gap: 8px; text-align: left; width: 100%; padding: 10px; margin-bottom: 4px; font: inherit; font-size: 14px; font-weight: 600; }
  .rail > :global(button:not(:disabled):hover) { background: var(--admin-hover); }
  .rail > :global(button[aria-current='step']) { background: var(--admin-accent-soft); color: var(--admin-accent-strong); }
  .rail > :global(button:disabled) { color: var(--admin-muted); cursor: default; }
  .number { display: inline-grid; place-items: center; width: 26px; height: 26px; flex: none; border: 1px solid var(--admin-border); border-radius: 50%; background: var(--admin-panel); font-size: 12px; }
  .number.current { background: var(--admin-accent); border-color: var(--admin-accent); color: var(--admin-on-action); }
  small { display: block; font-weight: 400; color: var(--admin-muted); }
  .step-body { min-width: 0; padding: 24px; }
  .step-count { margin: 0 0 5px; color: var(--admin-accent-strong); font-weight: 650; font-size: 12px; line-height: 1.6; }
  h2 { margin: 0; font-size: 22px; }
  h2:focus-visible { outline: 3px solid var(--admin-focus); outline-offset: 3px; }
  .actions { display: flex; gap: 10px; margin-top: 20px; }
  .actions :global(.continue) { margin-inline-start: auto; }
  @media (max-width: 650px) {
    .wizard { grid-template-columns: minmax(0, 1fr); }
    .rail { display: grid; grid-template-columns: repeat(var(--step-total), minmax(0, 1fr)); padding: 8px; border-right: 0; border-bottom: 1px solid var(--admin-border); border-radius: var(--admin-radius-panel) var(--admin-radius-panel) 0 0; }
    .rail > :global(button) { flex-direction: column; gap: 4px; font-size: 12px; text-align: center; padding: 6px 2px; margin: 0; }
    .rail small { display: none; }
    .step-body { padding: 16px; }
  }
</style>
