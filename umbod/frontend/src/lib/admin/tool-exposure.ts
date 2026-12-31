import { z } from 'zod';

const mode = z.enum(['direct', 'deferred', 'code_mode']);
const rule = z.strictObject({ mode });

export const internalProvider = z.strictObject({
  name: z.string().regex(/^(?!\.{1,2}$)[^/\\\s]+$/),
  key: z.string(),
  display_name: z.string().regex(/\S/),
  modes: z.array(mode).min(1).refine((values) => new Set(values).size === values.length),
  group_overrides: z.boolean()
}).refine((provider) => provider.key === 'internal:' + provider.name);

const groupRules = z.custom<object>((value): boolean => {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) return false;
  const prototype = Reflect.getPrototypeOf(value);
  return prototype === null || Object.getPrototypeOf(prototype) === null;
})
  .transform((value) => Object.entries(value))
  .pipe(z.array(z.tuple([z.string().min(1), rule])))
  .transform((entries) => Object.fromEntries(entries));

const policy = rule.extend({ groups: groupRules });
const revision = z.int().nonnegative();

export const exposureSchema = z.strictObject({ revision, policy });
export type ExposureMode = z.infer<typeof rule>['mode'];
