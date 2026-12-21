import { flushSync, mount, unmount } from 'svelte';
import SetupApp from '#lib/components/standalone-setup/SetupApp.svelte';
import { SetupSession } from '#lib/components/standalone-setup/setup-session.svelte.js';
import { setupRequest, type SetupHost } from '#lib/components/standalone-setup/setup-host.js';
import { createReviewResolver } from './reviews.js';

type ToolResult = { isError?: boolean; structuredContent?: unknown };

export class HostView {
  private current?: ReturnType<typeof mount>;
  private readonly resolve = createReviewResolver();

  constructor(
    private readonly target: HTMLElement,
    private readonly host: SetupHost,
    private readonly workspaceOrigin: string
  ) {}

  clear = (): void => {
    if (this.current) void unmount(this.current);
    this.current = undefined;
    this.target.replaceChildren();
  };

  show = ({ isError, structuredContent }: ToolResult): void => {
    this.clear();
    if (isError) return;
    const target = this.target;
    const setup = setupRequest(structuredContent);
    if (setup) {
      const session = new SetupSession(setup, this.host);
      this.current = flushSync(() => mount(SetupApp, { target, props: { session } }));
      return;
    }
    const render = this.resolve({ mechanism: 'embedded_review', content: structuredContent });
    if (!render) return;
    if (!this.workspaceOrigin || this.workspaceOrigin === 'null'
      || location.origin !== this.workspaceOrigin || window.origin !== this.workspaceOrigin) {
      target.textContent = 'This review is unavailable outside the trusted workspace.';
      return;
    }
    this.current = flushSync(() => render(target));
  };
}
