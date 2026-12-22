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

export const defaultMappings = z.strictObject({
  source: z.literal('built_in_default'), mappings: z.tuple([]),
  revision: z.literal('26b32c57f25fc6fa8254313a10b28e788c23e9377f03ea62c0252c608faefa74')
});
export const mappingOverride = z.strictObject({
  source: z.literal('admin_override'), revision, mappings: providerGroupMappingListSchema
});
export const providerGroupMappingsSchema = z.discriminatedUnion('source', [defaultMappings, mappingOverride]);

export const providerGroupMappingsPatchSchema = z.strictObject({
  operation: z.literal('set'), expected_revision: revision, mappings: providerGroupMappingListSchema
});

export type ProviderGroupMapping = z.infer<typeof providerGroupMappingSchema>;
export type ProviderGroupMappings = z.infer<typeof providerGroupMappingsSchema>;
export type ProviderGroupMappingsPatch = z.infer<typeof providerGroupMappingsPatchSchema>;
