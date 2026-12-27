import type { App } from '@modelcontextprotocol/ext-apps';
import { mediaTypes, picker, UploadSession, type Submit } from './session.js';

type Host = Pick<App, 'callServerTool' | 'ontoolinput' | 'ontoolinputpartial' | 'ontoolresult'
  | 'ontoolcancelled' | 'onteardown' | 'connect'>;

function render(target: HTMLElement, session: UploadSession, maximum: number): void {
  const zone = document.createElement('label');
  const input = document.createElement('input');
  input.type = 'file';
  input.accept = mediaTypes.join(',');
  const prompt = document.createElement('strong');
  prompt.textContent = 'Choose or drop one file';
  zone.append(prompt, input, `PDF, JPEG, PNG, GIF or WebP · Up to ${maximum.toLocaleString()} bytes`);
  const status = document.createElement('p');
  status.role = 'status';
  const button = document.createElement('button');
  button.textContent = 'Submit';
  button.disabled = true;
  function select(files: FileList | null): void {
    status.textContent = session.select(files);
    input.value = '';
    button.disabled = !session.ready;
  }
  input.onchange = (): void => select(input.files);
  input.oncancel = (): void => select(null);
  zone.ondragover = (event): void => event.preventDefault();
  zone.ondrop = (event): void => {
    event.preventDefault();
    select(event.dataTransfer?.files ?? null);
  };
  button.onclick = async (): Promise<void> => {
    if (!session.ready) return;
    button.disabled = true;
    zone.remove();
    status.textContent = 'Submitting…';
    status.textContent = await session.send();
  };
  target.replaceChildren(zone, status, button);
}

export async function connect(target: HTMLElement, app: Host): Promise<void> {
  let session: UploadSession | undefined;
  let closed = false;
  const submit: Submit = async (name, args, signal): Promise<boolean> => {
    const result = await app.callServerTool({ name, arguments: args }, { signal });
    return !result.isError && Object.hasOwn(result.structuredContent ?? {}, 'result');
  };
  function clear(): void {
    session?.dispose();
    session = undefined;
    target.replaceChildren();
  }
  app.ontoolinput = clear;
  app.ontoolinputpartial = clear;
  app.ontoolcancelled = clear;
  app.ontoolresult = ({ isError, structuredContent }): void => {
    if (closed) return;
    clear();
    const request = picker.safeParse(structuredContent);
    if (isError || !request.success) {
      target.textContent = 'File upload unavailable.';
      return;
    }
    session = new UploadSession(request.data, submit);
    render(target, session, request.data.maximum_bytes);
  };
  app.onteardown = (): Record<string, never> => {
    closed = true;
    clear();
    return {};
  };
  await app.connect().catch((): void => {
    if (closed) return;
    closed = true;
    clear();
    target.textContent = 'Could not connect to the MCP client.';
  });
}
