import { flushSync, mount, unmount } from 'svelte';
import { z } from 'zod';
import { createReviewState } from '#lib/components/deletion-review/create-review-state.js';
import DeletionReview from '../lib/components/deletion-review/DeletionReview.svelte';
import SetupApp from '#lib/components/standalone-setup/SetupApp.svelte';
import { SetupSession } from '#lib/components/standalone-setup/setup-session.svelte.js';
import { setupRequest, type SetupHost } from '#lib/components/standalone-setup/setup-host.js';

const deletionHandoff = z.object({
  result: z.strictObject({
    operation: z.literal('delete_connector'),
    result: z.strictObject({
      status: z.literal('waiting_for_user'),
      mechanism: z.literal('embedded_review'),
      resource_uri: z.literal('ui://umbod/connector-setup/index.html'),
      interaction_id: z.uuidv4(),
      expires_at: z.iso.datetime({ offset: true }).regex(/(?:Z|\+00:00)$/)
    })
  })
});

type ToolResult = { isError?: boolean; structuredContent?: unknown };

export class HostView {
  private current?: ReturnType<typeof mount>;
  private readonly deletionState = createReviewState();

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
    const handoff = deletionHandoff.safeParse(structuredContent).data;
    if (!handoff) return;
    if (location.origin !== this.workspaceOrigin || window.origin !== this.workspaceOrigin) {
      target.textContent = 'This review is unavailable outside the trusted workspace.';
      return;
    }
    const { interaction_id: interactionId, mechanism } = handoff.result.result;
    const props = { interactionId, mechanism, state: this.deletionState };
    this.current = flushSync(() => mount(DeletionReview, { target, props }));
  };
}
