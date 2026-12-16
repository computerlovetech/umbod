<script lang="ts">
  import type { Snippet } from 'svelte';
  import type { HTMLAnchorAttributes } from 'svelte/elements';
  import type { ButtonAppearance } from './button-appearance.js';
  import '#lib/styles/buttons.css';

  type Props = Omit<HTMLAnchorAttributes, 'children'> & ButtonAppearance & {
    children: Snippet;
  };

  let {
    children,
    variant = 'primary',
    size = 'normal',
    class: className,
    ...attributes
  }: Props = $props();
</script>

<a {...attributes} class={variant === 'unstyled' ? className : ['admin-shared-button', `admin-shared-button--${variant}`, `admin-shared-button--${size}`, className]}>
  {@render children()}
</a>
