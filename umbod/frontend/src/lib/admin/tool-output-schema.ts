import type { ToolOutputSchemaState } from '#lib/components/domains/tools/presentation.js';

export function normalizeNullableToolOutputSchema(
  schema: Record<string, unknown> | null
): ToolOutputSchemaState {
  return schema === null ? { status: 'not-declared' } : { status: 'available', schema };
}
