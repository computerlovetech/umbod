import type { ResolvedPathname } from '$app/types';
import type { AdminApi } from '../infrastructure/admin-api';

export class OperationFailure {
  constructor(readonly status: number, readonly data: Record<string, unknown>) {}
}
export class OperationRedirect {
  constructor(readonly location: ResolvedPathname) {}
}
export function operationFailure(status: number, data: Record<string, unknown>): OperationFailure {
  return new OperationFailure(status, data);
}
export function operationRedirect(location: ResolvedPathname): OperationRedirect { return new OperationRedirect(location); }
export type BrowserOperation = (api: AdminApi, data: FormData) => Promise<unknown>;
export type BrowserOperations = Record<string, BrowserOperation>;
