import type { z } from 'zod';
import type { requests, responses } from './activity-schemas.js';

export type ActivityScope = 'admin' | 'me';
type Resource = keyof typeof requests;
export type Query<K extends Resource> = z.infer<(typeof requests)[K]>;
export type Report<K extends Resource> = z.infer<(typeof responses)[K]>;

export type ActivityApi = {
  readonly [K in Resource]: (query: Query<K>, signal: AbortSignal) => Promise<Report<K>>;
};
