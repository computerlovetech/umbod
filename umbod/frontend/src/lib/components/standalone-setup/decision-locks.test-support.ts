import { vi } from 'vitest';

export function stubDecisionLocks(): void {
  vi.stubGlobal('navigator', { locks: {
    request: (name: string, ...args: [LockGrantedCallback<unknown>] | [LockOptions, LockGrantedCallback<unknown>]): Promise<unknown> => {
      const grant = args.length === 1 ? args[0] : args[1];
      return Promise.resolve(grant({ name, mode: 'exclusive' }));
    }
  } });
}
