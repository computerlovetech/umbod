import { App } from '@modelcontextprotocol/ext-apps';
import { afterEach, expect, test, vi } from 'vitest';
import { connect } from './host.js';

const request = { submit: 'sdk-upload.' + 'a'.repeat(64), ticket: '0'.repeat(64), maximum_bytes: 11 };
const handoff = { structuredContent: request, content: [] };
const data = '%PDF-secret';
const success = { content: [], structuredContent: { result: btoa(data) } };

async function start(): Promise<{ app: App; call: ReturnType<typeof vi.fn<App['callServerTool']>> }> {
  const app = new App({ name: 'upload', version: '1' });
  vi.spyOn(app, 'connect').mockResolvedValue();
  const call = vi.fn<App['callServerTool']>().mockResolvedValue(success);
  app.callServerTool = call;
  await connect(document.body, app);
  app.ontoolresult!(handoff);
  return { app, call };
}

afterEach((): void => {
  document.body.replaceChildren();
  vi.restoreAllMocks();
});

function control<T extends 'button' | 'input' | 'label'>(tag: T): HTMLElementTagNameMap[T] {
  const element = document.querySelector(tag);
  if (!element) throw new Error('Missing ' + tag);
  return element;
}

function pdf(name: string): File {
  return new File([data], name, { type: 'application/pdf' });
}

function transfer(files: File[]): DataTransfer {
  const transfer = new DataTransfer();
  for (const file of files) transfer.items.add(file);
  return transfer;
}

function drop(...files: File[]): void {
  const event = new Event('drop', { bubbles: true, cancelable: true });
  Object.defineProperty(event, 'dataTransfer', { value: transfer(files) });
  control('label').dispatchEvent(event);
  expect(event.defaultPrevented).toBe(true);
}

test('choosing at the limit sends only the explicit submission and clears the file', async (): Promise<void> => {
  const { call } = await start();
  const input = control('input');
  const button = control('button');
  expect(button.disabled).toBe(true);
  input.files = transfer([pdf('<img src=x>.pdf')]).files;
  input.dispatchEvent(new Event('change'));
  expect(document.querySelector('img')).toBeNull();
  expect(document.body.textContent).toContain('<img src=x>.pdf · application/pdf · 11 bytes');
  expect(call).not.toHaveBeenCalled();
  button.click();
  button.click();
  await vi.waitFor(() => expect(document.body.textContent).toContain('File processed.'));
  expect(call).toHaveBeenCalledExactlyOnceWith({
    name: request.submit,
    arguments: { ticket: request.ticket, file: { name: '<img src=x>.pdf', type: 'application/pdf', size: 11, data: btoa(data) } }
  }, expect.anything());
  expect(call.mock.calls[0][1]?.signal).toBeInstanceOf(AbortSignal);
  expect(button.disabled).toBe(true);
  expect(document.body.innerHTML).not.toContain(btoa(data));
  expect(document.body.innerHTML).not.toContain(request.ticket);
  expect(document.querySelector('input')).toBeNull();
});

test('each invalid drop clears the previous selection', async (): Promise<void> => {
  const { call } = await start();
  for (const invalid of [[pdf('a'), pdf('b')], [new File([], 'empty', { type: 'application/pdf' })],
    [new File([data + '!'], 'large', { type: 'application/pdf' })], [new File([data], 'unsupported')], [pdf('../file')]]) {
    drop(pdf('old.pdf'));
    expect(control('button').disabled).toBe(false);
    drop(...invalid);
    expect(document.body.textContent).not.toContain('old.pdf');
    expect(control('button').disabled).toBe(true);
  }
  expect(call).not.toHaveBeenCalled();
});

test.each([{ submit: 'another_tool' }, { submit: request.submit + 'b' }, { ticket: 'A'.repeat(64) },
  { maximum_bytes: 0 }, { maximum_bytes: 1.5 }, { maximum_bytes: '11' }, { file: data }])(
  'rejects malformed or extended picker results: %j', async (patch): Promise<void> => {
    const { app, call } = await start();
    drop(pdf('old.pdf'));
    const stale = control('button');
    app.ontoolresult!({ content: [], structuredContent: { ...request, ...patch } });
    stale.click();
    expect(document.querySelector('input')).toBeNull();
    expect(document.body.textContent).toBe('File upload unavailable.');
    expect(call).not.toHaveBeenCalled();
  }
);

test('input, partial input, cancellation and failed results invalidate a pending read', async (): Promise<void> => {
  const { app, call } = await start();
  for (const clear of [app.ontoolinput!, app.ontoolinputpartial!, app.ontoolcancelled!,
    (): void => app.ontoolresult!({ ...handoff, isError: true })]) {
    app.ontoolresult!(handoff);
    drop(pdf('old.pdf'));
    control('button').click();
    clear({});
    expect(document.querySelector('button')).toBeNull();
  }
  await Promise.resolve();
  expect(call).not.toHaveBeenCalled();
});

test('replacing a pending drop aborts the call and teardown permanently closes the picker', async (): Promise<void> => {
  const { app, call } = await start();
  const pending = Promise.withResolvers<typeof success>();
  call.mockReturnValueOnce(pending.promise);
  drop(pdf('old.pdf'));
  control('button').click();
  await vi.waitFor(() => expect(call).toHaveBeenCalledTimes(1));
  app.ontoolresult!(handoff);
  expect(call.mock.calls[0][1]?.signal?.aborted).toBe(true);
  pending.resolve(success);
  await pending.promise;
  expect(control('button').disabled).toBe(true);
  expect(document.body.textContent).not.toContain('processed');
  drop(pdf('new.pdf'));
  await app.onteardown!({}, { mcpReq: {
    id: 1, method: 'ui/resource-teardown', requestState: () => undefined,
    signal: new AbortController().signal, send: vi.fn(), notify: vi.fn()
  } });
  app.ontoolresult!(handoff);
  expect(document.body.childElementCount).toBe(0);
});

test('failure and uncertain outcomes never expose host data or replay', async (): Promise<void> => {
  const { app, call } = await start();
  call.mockResolvedValueOnce({ ...success, isError: true }).mockRejectedValueOnce(new Error(data))
    .mockResolvedValueOnce({ content: [] });
  for (let count = 1; count <= 3; count++) {
    app.ontoolresult!(handoff);
    drop(pdf('file.pdf'));
    control('button').click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('Upload not confirmed'));
    control('button').click();
    expect(document.body.textContent).not.toContain(data);
    expect(document.body.textContent).not.toContain(btoa(data));
    expect(call).toHaveBeenCalledTimes(count);
  }
});
