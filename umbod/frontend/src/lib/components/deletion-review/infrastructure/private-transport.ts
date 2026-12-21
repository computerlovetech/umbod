import { conflictSchema } from '../domain/review.js';
import type { z } from 'zod';
import type { RequestContract, Transport } from './transport.js';

export class SchemaValidationError extends Error {
  constructor(readonly direction: 'inbound' | 'outbound', readonly issues: z.core.$ZodIssue[]) {
    super(`Invalid review data (${direction})`);
  }
}

export class ReviewRequestError extends Error {
  constructor(readonly status: number, readonly code?: z.infer<typeof conflictSchema>['detail']['code']) {
    super('Review request failed');
  }
}

export class PrivateTransport implements Transport {
  constructor(private readonly send: typeof fetch) {}

  async request<T>(contract: RequestContract<T>): Promise<T> {
    const headers = new Headers({ 'X-Umbod-Web-Request': '1' });
    let body: string | undefined;
    if (contract.method === 'POST') {
      const parsed = contract.inputSchema.safeParse(contract.body);
      if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
      headers.set('Content-Type', 'application/json');
      body = JSON.stringify(parsed.data);
    }
    const response = await this.send(contract.path, {
      method: contract.method, headers, body, credentials: 'same-origin', mode: 'same-origin',
      cache: 'no-store', redirect: 'error', referrerPolicy: 'strict-origin',
      signal: AbortSignal.any([contract.signal, AbortSignal.timeout(30_000)])
    });
    if (response.status === 409) {
      const conflict = conflictSchema.safeParse(await response.json().catch(() => undefined));
      throw new ReviewRequestError(response.status, conflict.data?.detail.code);
    }
    if (response.status !== 200) throw new ReviewRequestError(response.status);
    const parsed = contract.outputSchema.safeParse(await response.json());
    if (!parsed.success) throw new SchemaValidationError('inbound', parsed.error.issues);
    return parsed.data;
  }
}
