import { setImmediate } from 'node:timers/promises';

export async function afterPendingUpdates<T>(read: () => T): Promise<T> {
  await setImmediate();
  return read();
}
