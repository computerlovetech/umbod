export type DecisionMarker = { target: string; value: string };

export interface DecisionMarkers {
  pending(id: string): DecisionMarker | undefined;
  begin(id: string, expiresAt: string, target: string, signal: AbortSignal): Promise<DecisionMarker | undefined>;
  clear(id: string, marker: DecisionMarker): Promise<boolean>;
}

export class BrowserDecisionMarkers implements DecisionMarkers {
  constructor(private readonly prefix = 'umbod:personal-oauth:pending:') {}

  pending(id: string): DecisionMarker | undefined {
    try {
      const value = localStorage.getItem(this.prefix + id);
      if (value === null) return;
      return { value, target: value.includes(':') ? value.slice(value.indexOf(':') + 1) : '' };
    } catch {
      return { value: '', target: '' };
    }
  }

  async begin(id: string, expiresAt: string, target: string, signal: AbortSignal): Promise<DecisionMarker | undefined> {
    const key = this.prefix + id;
    try {
      return await navigator.locks.request(key, { ifAvailable: true }, (lock) => {
        const expiry = Date.parse(expiresAt);
        if (!lock || signal.aborted || expiry <= Date.now()) return;
        for (let index = localStorage.length - 1; index >= 0; index--) {
          const candidate = localStorage.key(index);
          if (candidate?.startsWith(this.prefix) && Number(localStorage.getItem(candidate)?.split(/[:#]/, 1)[0]) <= Date.now()) {
            localStorage.removeItem(candidate);
          }
        }
        if (localStorage.getItem(key) !== null) return;
        const value = `${expiry}#${crypto.randomUUID()}:${target}`;
        localStorage.setItem(key, value);
        if (localStorage.getItem(key) === value) return { target, value };
      });
    } catch {
      return;
    }
  }

  async clear(id: string, marker: DecisionMarker): Promise<boolean> {
    const key = this.prefix + id;
    try {
      return await navigator.locks.request(key, () => {
        if (!marker.value || localStorage.getItem(key) !== marker.value) return false;
        localStorage.removeItem(key);
        return true;
      });
    } catch {
      return false;
    }
  }
}
