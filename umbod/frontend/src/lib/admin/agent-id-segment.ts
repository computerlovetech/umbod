import { agentIdSchema } from './agent-tokens/domain/schemas';
import { SchemaValidationError } from './infrastructure/transport';

export function agentIdSegment(id: string): string {
  const parsed = agentIdSchema.safeParse(id);
  if (!parsed.success) throw new SchemaValidationError('outbound', parsed.error.issues);
  return parsed.data;
}
