import { createRawSnippet, mount, tick, unmount } from 'svelte';
import { expect, test } from 'vitest';
import SubpageContainer from './SubpageContainer.svelte';

test.each([
  { props: {}, expectedHeading: 'h1' },
  { props: { headingLevel: 2 as const }, expectedHeading: 'h2' }
])('renders the title as $expectedHeading without moving the actions or content', async ({ props, expectedHeading }): Promise<void> => {
  const target = document.createElement('div');
  document.body.append(target);
  const component = mount(SubpageContainer, {
    target,
    props: {
      ...props,
      title: 'Groups',
      headingId: 'groups-title',
      actions: createRawSnippet(() => ({ render: (): string => '<button type="button">Add Group</button>' })),
      children: createRawSnippet(() => ({ render: (): string => '<p>No groups yet.</p>' }))
    }
  });
  try {
    await tick();
    expect(target.querySelector(`header ${expectedHeading}#groups-title`)?.textContent).toBe('Groups');
    expect(target.querySelectorAll('h1, h2')).toHaveLength(1);
    expect(target.querySelector('header button')?.textContent).toBe('Add Group');
    expect(target.querySelector('header + p')?.textContent).toBe('No groups yet.');
  } finally {
    await unmount(component);
    target.remove();
  }
});
