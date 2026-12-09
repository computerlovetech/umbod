import { assert } from 'vitest';

export function fetchUrl(input: RequestInfo | URL): string {
  if (typeof input === 'string') return input;
  if (input instanceof URL) return input.href;
  return input.url;
}

export function parseJsonText(value: unknown): unknown {
  assert(typeof value === 'string', 'Expected JSON text');
  return JSON.parse(value);
}
