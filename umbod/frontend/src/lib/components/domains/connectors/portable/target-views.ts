export function viewsFor(...kinds: string[]): <T extends { readonly kind: string }>(...entries: T[]) => readonly T[] {
  const expected = new Set(kinds);
  if (expected.size !== kinds.length || expected.has('') || expected.has('configuration')) {
    throw new Error('Invalid portable target kind');
  }
  return <T extends { readonly kind: string }>(...entries: T[]): readonly T[] => {
    const remaining = new Set(expected);
    for (const entry of entries) {
      if (!remaining.delete(entry.kind)) throw new Error('Duplicate or unknown portable target view');
    }
    if (remaining.size) throw new Error('Missing portable target view');
    return Object.freeze(entries.map((entry) => Object.freeze(entry)));
  };
}

export const targetViews = viewsFor('http');
