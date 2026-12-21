import { z } from 'zod';

export function browserInteractionId(location: Pick<Location, 'pathname' | 'search' | 'hash'>): string | undefined {
  if (location.search || location.hash) return;
  const match = /^\/api\/admin\/connector-deletion-reviews\/([^/]+)\/review$/.exec(location.pathname);
  return z.uuidv4().safeParse(match?.[1]).data;
}
