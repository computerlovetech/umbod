import { publicConfigurationProvider, type PublicConfigurationProvider } from './public-configuration';
import { z } from 'zod';

export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE' | 'OPTIONS';

export type TransportRequestBody =
  | { kind: 'absent' }
  | { kind: 'json'; value: unknown; schema: z.ZodType<unknown> }
  | { kind: 'raw'; value: File; schema: z.ZodType<File>; headers: Record<string, string> }
  | { kind: 'multipart'; form: FormData; metadata: unknown; metadataSchema: z.ZodType<unknown> };

export const groupInstanceHeaderSchema = z.string().regex(/^[\x21-\x2b\x2d-\x7e]+$/);

const conditionalHeadersSchema = z.strictObject({
  'X-Umbod-Setup-Id': z.uuid().optional(),
  'If-Match': z.string().regex(/^"[\x21\x23-\x2b\x2d-\x7e]+"$/).optional(),
  'Group-Instance': groupInstanceHeaderSchema.optional()
});

export interface TransportRequest<TOut> {
  method: HttpMethod;
  path: string;
  outputSchema?: z.ZodType<TOut>;
  requestBody?: TransportRequestBody;
  body?: unknown;
  inputSchema?: z.ZodType<unknown>;
  signal?: AbortSignal;
  redirect?: 'error';
  privateSameOrigin?: true;
  expectedStatus?: number;
  responseBody?: 'headers' | { kind: 'text' | 'bytes'; maxBytes: number } | { kind: 'json-with-headers'; headers: readonly string[] };
  conditionalHeaders?: z.infer<typeof conditionalHeadersSchema>;
  apiEndpoint?: { method: HttpMethod; path: string };
}

export interface Transport {
  request<TOut>(opts: TransportRequest<TOut>): Promise<TOut>;
}

export class SchemaValidationError extends Error {
  constructor(
    readonly direction: 'outbound' | 'inbound',
    readonly issues: z.core.$ZodIssue[]
  ) {
    super(`Schema validation failed (${direction}): ${z.prettifyError({ issues })}`);
    this.name = 'SchemaValidationError';
  }
}

export class HttpError extends Error {
  constructor(
    readonly status: number,
    readonly statusText: string,
    readonly body: unknown
  ) {
    super(`HTTP ${status}: ${statusText}`);
    this.name = 'HttpError';
  }
}

export class ResponseTooLargeError extends Error {
  constructor(readonly maxBytes: number) {
    super(`Response exceeds ${maxBytes} bytes`);
    this.name = 'ResponseTooLargeError';
  }
}

export class NetworkError extends Error {
  constructor(readonly cause: unknown) {
    super('The service could not be reached');
    this.name = 'NetworkError';
  }
}

export function isOperationalError(error: unknown): error is HttpError | NetworkError {
  return error instanceof HttpError || error instanceof NetworkError;
}

export interface BrowserTransportConfig {
  fetch?: typeof globalThis.fetch;
  configuration?: PublicConfigurationProvider;
  bearerToken?: () => string | undefined;
  origin?: () => string;
}

export class AuthenticationRequiredError extends Error {
  constructor() { super('Authentication is required'); this.name = 'AuthenticationRequiredError'; }
}

export function navigateToSignIn(): void {
  const returnPath = `${window.location.pathname}${window.location.search}${window.location.hash}`;
  window.location.assign(`/oauth2/sign_in?rd=${encodeURIComponent(returnPath)}`);
}

class HttpTransport implements Transport {
  constructor(private readonly config: BrowserTransportConfig) {}

  async request<TOut>(opts: TransportRequest<TOut>): Promise<TOut> {
    if (typeof opts.responseBody === 'object' && 'maxBytes' in opts.responseBody &&
      (!Number.isInteger(opts.responseBody.maxBytes) || opts.responseBody.maxBytes <= 0)) {
      throw new RangeError('Response maxBytes must be a positive integer');
    }
    const init = this.buildRequestInit(opts);
    const base = opts.privateSameOrigin ? '/api' : (await (this.config.configuration ?? publicConfigurationProvider).get()).apiBaseUrl;
    const url = this.requestUrl(opts, base);
    const request = this.config.fetch ?? globalThis.fetch;
    let response: Response;
    try {
      const privacy: RequestInit = opts.privateSameOrigin
        ? { mode: 'same-origin', cache: 'no-store', referrerPolicy: 'strict-origin', redirect: 'error' }
        : { redirect: opts.apiEndpoint ? 'error' : opts.redirect };
      response = await request(url, { ...init, ...privacy, signal: opts.signal, credentials: 'same-origin' });
    } catch (error) {
      if (opts.signal?.aborted) throw error;
      throw new NetworkError(error);
    }

    if (response.status === 401) {
      throw new AuthenticationRequiredError();
    }

    if (!response.ok) {
      const body: unknown = await response.json().catch(() => null);
      throw new HttpError(response.status, response.statusText, body);
    }

    if (opts.expectedStatus !== undefined && response.status !== opts.expectedStatus) {
      throw new Error(`Expected HTTP ${opts.expectedStatus}, received ${response.status}`);
    }

    if (opts.outputSchema === undefined) {
      return undefined as TOut;
    }

    const payload = await this.readPayload(response, opts.responseBody);
    const parsed = opts.outputSchema.safeParse(payload);
    if (!parsed.success) {
      throw new SchemaValidationError('inbound', parsed.error.issues);
    }

    return parsed.data;
  }

  private async readPayload(response: Response, mode: TransportRequest<unknown>['responseBody']): Promise<unknown> {
    if (mode === 'headers') return { allow: response.headers.get('Allow') };
    switch (mode?.kind) {
      case 'bytes': return this.readBytes(response, mode.maxBytes);
      case 'text': return this.readText(response, mode.maxBytes);
      case 'json-with-headers': {
        const body: unknown = await response.json();
        return { body, headers: Object.fromEntries(mode.headers.map((name) => [name, response.headers.get(name)])) };
      }
      default: return response.json();
    }
  }

  private async readText(response: Response, maxBytes: number): Promise<string> {
    const decoder = new TextDecoder('utf-8', { fatal: true });
    const parts: string[] = [];
    return this.readBounded(response, maxBytes, (chunk): void => {
      parts.push(decoder.decode(chunk, { stream: true }));
    }, (): string => {
      parts.push(decoder.decode());
      return parts.join('');
    });
  }

  private async readBytes(response: Response, maxBytes: number): Promise<Uint8Array> {
    const parts: Uint8Array[] = [];
    return this.readBounded(response, maxBytes, (chunk): void => {
      parts.push(chunk.slice());
    }, (bytesRead: number): Uint8Array => {
      const bytes = new Uint8Array(bytesRead);
      let offset = 0;
      for (const part of parts) {
        bytes.set(part, offset);
        offset += part.byteLength;
      }
      return bytes;
    });
  }

  private async readBounded<T>(response: Response, maxBytes: number, consume: (chunk: Uint8Array) => void, complete: (bytesRead: number) => T): Promise<T> {
    const reader = response.body?.getReader();
    try {
      const contentLength = response.headers.get('Content-Length');
      if (contentLength !== null && Number(contentLength) > maxBytes) throw new ResponseTooLargeError(maxBytes);
      if (reader === undefined) return complete(0);
      let bytesRead = 0;
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) break;
        bytesRead += chunk.value.byteLength;
        if (bytesRead > maxBytes) throw new ResponseTooLargeError(maxBytes);
        consume(chunk.value);
      }
      return complete(bytesRead);
    } catch (error) {
      await reader?.cancel().catch(() => undefined);
      throw error;
    } finally {
      reader?.releaseLock();
    }
  }

  private requestUrl(opts: TransportRequest<unknown>, base: string): string {
    if (opts.apiEndpoint === undefined) return `${base.replace(/\/$/, '')}${opts.path}`;
    const relativeBase = base.startsWith('/');
    const api = relativeBase ? new URL(base, this.config.origin?.() ?? window.location.origin) : new URL(base);
    const expected = `${api.pathname.replace(/\/$/, '')}${opts.apiEndpoint.path}`;
    const url = new URL(opts.path, api.origin);
    if (opts.method !== opts.apiEndpoint.method || url.origin !== api.origin || url.pathname !== expected || url.username || url.password || url.search || url.hash) throw new Error('Unsafe API endpoint');
    return relativeBase ? url.pathname : url.href;
  }

  private buildRequestInit(opts: TransportRequest<unknown>): RequestInit {
    const requestBody = opts.requestBody ?? this.legacyRequestBody(opts) ?? { kind: 'absent' };
    const conditional = opts.conditionalHeaders ? this.parseOutbound(conditionalHeadersSchema, opts.conditionalHeaders) : {};
    if (requestBody.kind === 'absent') {
      return { method: opts.method, headers: { ...this.authRequestHeaders().headers, ...conditional } };
    }
    if (requestBody.kind === 'raw') {
      const body = this.parseOutbound(requestBody.schema, requestBody.value);
      return { method: opts.method, headers: { ...this.authRequestHeaders().headers, ...requestBody.headers, ...conditional }, body };
    }
    if (requestBody.kind === 'multipart') {
      this.parseOutbound(requestBody.metadataSchema, requestBody.metadata);
      return { method: opts.method, headers: { ...this.authRequestHeaders().headers, ...conditional }, body: requestBody.form };
    }
    const parsed = this.parseOutbound(requestBody.schema, requestBody.value);
    return {
      method: opts.method,
      headers: { ...this.authRequestHeaders().headers, 'content-type': 'application/json', ...conditional },
      body: JSON.stringify(parsed)
    };
  }

  private legacyRequestBody(opts: TransportRequest<unknown>): TransportRequestBody | undefined {
    if (opts.body === undefined) return undefined;
    if (opts.inputSchema === undefined) throw new Error(`Missing inputSchema for ${opts.method} ${opts.path}`);
    return { kind: 'json', value: opts.body, schema: opts.inputSchema };
  }

  private parseOutbound<T>(schema: z.ZodType<T>, value: unknown): T {
    const parsed = schema.safeParse(value);
    if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
    return parsed.data;
  }

  private authRequestHeaders(): { headers: Record<string, string> } {
    const token = this.config.bearerToken?.();
    return { headers: { 'X-Umbod-Web-Request': '1', ...(token ? { authorization: `Bearer ${token}` } : {}) } };
  }
}

export function browserTransport(config: BrowserTransportConfig = {}): Transport {
  return new HttpTransport(config);
}
