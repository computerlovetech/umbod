import { z } from 'zod';
import { SchemaValidationError, type Transport } from '#lib/admin/infrastructure/transport.js';

const cursorSchema = z.string().regex(/^[A-Za-z0-9_-]{1,256}$/);
const requestSchema = z.strictObject({
  page_size: z.int().min(1).max(200),
  cursor: cursorSchema.optional()
});
const pageInfoSchema = z.object({
  next_cursor: cursorSchema.nullable(),
  has_more: z.boolean()
}).refine(({ next_cursor, has_more }): boolean => has_more === (next_cursor !== null));

export type PageRequest = z.infer<typeof requestSchema>;
export type CollectionPage<T> = z.infer<ReturnType<typeof pageSchema<T>>>;

export function validatePageRequest(request: PageRequest): PageRequest {
  const result = requestSchema.safeParse(request);
  if (!result.success) throw new SchemaValidationError('outbound', result.error.issues);
  return result.data;
}

function pageSchema<T>(item: z.ZodType<T>, { page_size, cursor }: PageRequest): z.ZodObject<{ items: z.ZodArray<z.ZodType<T>>; page: typeof pageInfoSchema }> {
  return z.object({
    items: z.array(item).min(cursor === undefined ? 0 : 1).max(page_size),
    page: pageInfoSchema
  }).refine(({ items, page }): boolean =>
    page.next_cursor !== cursor && (!page.has_more || items.length === page_size)
  );
}

export async function requestPage<T>(
  transport: Transport, path: string, item: z.ZodType<T>, request: PageRequest, signal?: AbortSignal
): Promise<CollectionPage<T>> {
  const validated = validatePageRequest(request);
  const params = new URLSearchParams({ page_size: String(validated.page_size) });
  if (validated.cursor !== undefined) params.set('cursor', validated.cursor);
  return transport.request({
    method: 'GET', path: `${path}?${params}`, outputSchema: pageSchema(item, validated), signal
  });
}
