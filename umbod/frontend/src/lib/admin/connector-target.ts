import { z } from 'zod';
import { connectorKindSchema } from './capability-descriptions';

export const connectorTargetSchema = z.strictObject({
  kind: connectorKindSchema,
  id: z.string().min(1).refine((id) => id === id.trim() && id !== '.' && id !== '..')
});
