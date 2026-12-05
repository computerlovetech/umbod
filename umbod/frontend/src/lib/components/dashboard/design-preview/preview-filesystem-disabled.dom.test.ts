import { afterEach, describe, expect, it } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import DashboardPreview from './DashboardPreview.svelte';

let component: ReturnType<typeof mount> | null = null;

afterEach((): void => {
  if (component !== null) unmount(component);
  component = null;
  document.body.innerHTML = '';
});

function filesLinks(): number {
  return document.querySelectorAll('a[href="/files"]').length;
}

describe('preview sidebar and the optional filesystem', (): void => {
  it('offers Files when the deployment has the filesystem', (): void => {
    component = mount(DashboardPreview, { target: document.body });
    flushSync();
    expect(filesLinks()).toBeGreaterThan(0);
  });

  it('omits Files when the deployment has no filesystem', (): void => {
    component = mount(DashboardPreview, { target: document.body, props: { filesystemEnabled: false } });
    flushSync();
    expect(filesLinks()).toBe(0);
  });
});
