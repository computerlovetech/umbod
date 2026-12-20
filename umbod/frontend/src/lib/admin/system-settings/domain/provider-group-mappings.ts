import { z } from 'zod';
import { hasNonBlankBackendText } from '#lib/text-validation.js';

const literalString = z.string()
  .refine(hasNonBlankBackendText, 'Must not be blank')
  .refine((value): boolean => !/[\uD800-\uDFFF]/u.test(value), 'Must be valid Unicode');

const providerGroupMappingSchema = z.strictObject({
  external_value: literalString,
  group_id: literalString
});

export const providerGroupMappingListSchema = z.array(providerGroupMappingSchema).superRefine((mappings, context): void => {
  const seen = new Set<string>();
  mappings.forEach(({ external_value, group_id }, index): void => {
    const row = JSON.stringify([external_value, group_id]);
    if (seen.has(row)) context.addIssue({ code: 'custom', path: [index], message: 'Remove duplicate mappings before saving.' });
    seen.add(row);
  });
});

const revision = z.string().regex(/^[0-9a-f]{64}$/);

export const providerGroupMappingsSchema = z.discriminatedUnion('source', [
  z.strictObject({ source: z.literal('built_in_default'), revision, mappings: z.tuple([]) }),
  z.strictObject({ source: z.literal('admin_override'), revision, mappings: providerGroupMappingListSchema })
]);

export const providerGroupMappingsPatchSchema = z.discriminatedUnion('operation', [
  z.strictObject({ operation: z.literal('set'), expected_revision: revision, mappings: providerGroupMappingListSchema }),
  z.strictObject({ operation: z.literal('reset'), expected_revision: revision })
]);

export type ProviderGroupMapping = z.infer<typeof providerGroupMappingSchema>;
export type ProviderGroupMappings = z.infer<typeof providerGroupMappingsSchema>;
export type ProviderGroupMappingsPatch = z.infer<typeof providerGroupMappingsPatchSchema>;
