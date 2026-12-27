import { App } from '@modelcontextprotocol/ext-apps';
import { setupAction, setupResponse, type Action, type Response, type SetupHost } from '#lib/components/standalone-setup/setup-host.js';
import { HostView } from './host-view.js';
import '#lib/styles/theme.css';
import './surface.css';

class McpHost implements SetupHost {
  constructor(private readonly app: App) {}

  async execute(id: string, action: Action, signal: AbortSignal): Promise<Response | undefined> {
    const request = setupAction.safeParse(action);
    if (!request.success) return;
    const result = await this.app.callServerTool({
      name: 'connector_setup_action', arguments: { setup_id: id, ...request.data }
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
    target.textContent = 'Open a connector review request in your MCP client.';
    return;
  }
  const app = new App({ name: 'Umbod connector review', version: '1.0.0' });
  const view = new HostView(target, new McpHost(app), '__UMBOD_ADMIN_REVIEW_ORIGIN__');
  app.ontoolinput = view.clear;
  app.ontoolinputpartial = view.clear;
  app.ontoolresult = view.show;
  app.ontoolcancelled = view.clear;
  app.onteardown = (): Record<string, never> => {
    view.clear();
    return {};
  };
  void app.connect().catch(() => {
    view.clear();
    target.textContent = 'Connector review could not connect to your MCP client. Check the request status before trying again.';
  });
}

const root = document.querySelector('main');
if (root) connect(root);
