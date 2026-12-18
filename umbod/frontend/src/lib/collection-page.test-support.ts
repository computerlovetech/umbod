import { HttpError } from '#lib/admin/infrastructure/transport.js';
import { validatePageRequest, type CollectionPage, type PageRequest } from './collection-page';

export class InMemoryPages {
  private readonly projections = new Map<string, Map<string, number>>();

  read<T>(items: readonly T[], request: PageRequest, scope: string, signal?: AbortSignal): CollectionPage<T> {
    signal?.throwIfAborted();
    const { page_size, cursor } = validatePageRequest(request);
    const projection = JSON.stringify([scope, page_size, items]);
    const cursors = this.projections.get(projection) ?? new Map<string, number>();
    const start = cursor === undefined ? 0 : cursors.get(cursor);
    if (start === undefined) {
      throw new HttpError(422, 'Invalid cursor', { detail: {
        code: 'validation_error', issues: [{ path: 'query.cursor', code: 'invalid_cursor' }]
      } });
    }
    const end = start + page_size;
    const next_cursor = end < items.length ? this.cursorAt(cursors, end) : null;
    if (next_cursor !== null) this.projections.set(projection, cursors);
    return { items: items.slice(start, end), page: { next_cursor, has_more: next_cursor !== null } };
  }

  private cursorAt(cursors: Map<string, number>, offset: number): string {
    for (const [cursor, position] of cursors) if (position === offset) return cursor;
    const cursor = crypto.randomUUID();
    cursors.set(cursor, offset);
    return cursor;
  }
}
