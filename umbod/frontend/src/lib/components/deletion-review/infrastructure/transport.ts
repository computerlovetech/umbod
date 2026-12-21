import type { z } from 'zod';

export type RequestContract<T> = {
  path: string;
  outputSchema: z.ZodType<T>;
  signal: AbortSignal;
} & ({ method: 'GET' } | { method: 'POST'; body: unknown; inputSchema: z.ZodType });

export interface Transport {
  request<T>(contract: RequestContract<T>): Promise<T>;
}
