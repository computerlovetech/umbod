import * as z from 'zod/mini';

export const picker = z.strictObject({
  submit: z.string().check(z.regex(/^sdk-upload\.[a-f0-9]{64}$/)),
  ticket: z.string().check(z.regex(/^[a-f0-9]{64}$/)),
  maximum_bytes: z.int().check(z.positive())
});

export const mediaTypes = ['application/pdf', 'image/jpeg', 'image/png', 'image/gif', 'image/webp'];

type Request = z.infer<typeof picker>;
type FilePayload = { name: string; type: string; size: number; data: string };
export type Submit = (name: string, args: { ticket: string; file: FilePayload }, signal: AbortSignal) => Promise<boolean>;

function encode(bytes: Uint8Array): string {
  const block = 3 * 8192;
  const parts: string[] = [];
  for (let i = 0; i < bytes.length; i += block) {
    parts.push(btoa(String.fromCharCode(...bytes.subarray(i, i + block))));
  }
  return parts.join('');
}

function selectionError(file: File, maximum: number): string {
  if (!file.size || file.size > maximum) return 'Choose a non-empty file within the size limit.';
  if (!mediaTypes.includes(file.type)) return 'Unsupported file type.';
  if (!file.name || file.name === '.' || file.name === '..' || [...file.name].length > 255
    || /[/\\]|\p{Cc}/u.test(file.name)) return 'Invalid file name.';
  return '';
}

export class UploadSession {
  private selected?: File;
  private started = false;
  private readonly controller = new AbortController();

  constructor(private readonly request: Request, private readonly submit: Submit) {}

  get ready(): boolean {
    return !!this.selected;
  }

  select(files: FileList | null): string {
    if (this.started || this.controller.signal.aborted) return '';
    this.selected = undefined;
    if (files?.length !== 1) return 'Choose one file.';
    const file = files[0];
    const error = selectionError(file, this.request.maximum_bytes);
    if (error) return error;
    this.selected = file;
    return `${file.name} · ${file.type} · ${file.size.toLocaleString()} bytes`;
  }

  dispose(): void {
    this.selected = undefined;
    this.controller.abort();
  }

  async send(): Promise<string> {
    const file = this.selected;
    if (!file) return '';
    this.started = true;
    this.selected = undefined;
    const { signal } = this.controller;
    const bytes = await file.arrayBuffer().catch(() => undefined);
    if (signal.aborted) return '';
    if (bytes?.byteLength !== file.size) return 'Could not read the file.';
    const { name, type, size } = file;
    const { submit, ticket } = this.request;
    const success = await this.submit(submit, {
      ticket, file: { name, type, size, data: encode(new Uint8Array(bytes)) }
    }, signal).catch(() => false);
    if (signal.aborted) return '';
    return success ? 'File processed.' : 'Upload not confirmed. Check the result before trying again.';
  }
}
