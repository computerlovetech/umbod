import { App } from '@modelcontextprotocol/ext-apps';
import { flushSync, mount, unmount } from 'svelte';
import SetupApp from '#lib/components/standalone-setup/SetupApp.svelte';
import { SetupSession } from '#lib/components/standalone-setup/setup-session.svelte.js';
import { setupResponse, setupRequest, type Action, type Response, type SetupHost } from '#lib/components/standalone-setup/setup-host.js';
import '#lib/styles/theme.css';
import './surface.css';

class McpHost implements SetupHost {
  constructor(private readonly app: App) {}

  async execute(id: string, action: Action, signal: AbortSignal): Promise<Response | undefined> {
    const result = await this.app.callServerTool({
      name: 'connector_setup_action', arguments: { setup_id: id, ...action }
    }, { signal, timeout: 30_000 }).catch(() => undefined);
    if (!result || result.isError) return;
    return setupResponse(result.structuredContent, result._meta?.['umbod/configuration']);
  }

  async open(url: string): Promise<boolean> {
    return this.app.openLink({ url }).then((result) => !result.isError, () => false);
  }
}

function connect(target: HTMLElement): void {
  if (window.parent === window) {
    target.textContent = 'Open a connector setup request in your MCP client.';
    return;
  }
  const app = new App({ name: 'Umbod connector setup', version: '1.0.0' });
  const host = new McpHost(app);
  let current: ReturnType<typeof mount> | undefined;
  function clear(): void {
    if (current) void unmount(current);
    current = undefined;
    target.replaceChildren();
  }
  app.ontoolresult = (result): void => {
    clear();
    const request = setupRequest(result.structuredContent);
    if (!request || result.isError) return;
    const session = new SetupSession(request, host);
    current = flushSync(() => mount(SetupApp, { target, props: { session } }));
  };
  app.ontoolcancelled = clear;
  app.onteardown = (): Record<string, never> => {
    clear();
    return {};
  };
  void app.connect().catch(() => {
    clear();
    target.textContent = 'Open the setup link in the conversation to continue.';
  });
}

const root = document.querySelector('main');
if (root) connect(root);
