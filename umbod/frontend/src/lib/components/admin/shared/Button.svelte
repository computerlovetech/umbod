<script lang="ts">
  import type { Snippet } from 'svelte';
  import type { HTMLButtonAttributes } from 'svelte/elements';
  import '#lib/styles/buttons.css';
  import { attachButtonTooltip } from './button-tooltip.js';

  type Props = Omit<HTMLButtonAttributes, 'children'> & {
    children: Snippet;
    variant?: 'primary' | 'secondary' | 'soft' | 'danger' | 'quiet' | 'unstyled';
    size?: 'normal' | 'compact';
    iconOnly?: boolean;
    tooltip?: string;
    ref?: HTMLButtonElement;
  };

  let {
    children,
    variant = 'primary',
    size = 'normal',
    iconOnly = false,
    tooltip,
    ref = $bindable(),
    type = 'button',
    class: className,
    title,
    'aria-describedby': describedBy,
    ...attributes
  }: Props = $props();

  const id = $props.id();
  const tooltipId = `${id}-tooltip`;
  const tooltipAttachment = attachButtonTooltip(tooltipId);
</script>

<button
  {...attributes}
  bind:this={ref}
  {type}
  title={tooltip ? undefined : title}
  aria-describedby={tooltip && tooltip !== attributes['aria-label'] ? (describedBy ? `${describedBy} ${tooltipId}` : tooltipId) : describedBy}
  class={variant === 'unstyled' ? className : ['admin-shared-button', `admin-shared-button--${variant}`, `admin-shared-button--${size}`, { 'admin-shared-button--icon': iconOnly }, className]}
  {@attach tooltip && !attributes.disabled ? tooltipAttachment : undefined}
>
  {@render children()}
</button>
{#if tooltip}
  <span id={tooltipId} class="admin-shared-button-tooltip" role="tooltip" popover="manual" hidden><span>{tooltip}</span></span>
{/if}
