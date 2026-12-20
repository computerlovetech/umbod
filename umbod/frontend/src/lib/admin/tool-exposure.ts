import { z } from 'zod';

const mode = z.enum(['direct', 'deferred', 'code_mode']);
const rule = z.strictObject({ mode });

const internalProvider = z.strictObject({
  name: z.string().regex(/^(?!\.{1,2}$)[^/\\\s]+$/),
  key: z.string(),
  display_name: z.string().regex(/\S/),
  modes: z.array(mode).min(1).refine((values) => new Set(values).size === values.length),
  group_overrides: z.boolean()
}).refine((provider) => provider.key === 'internal:' + provider.name);

export const internalProvidersSchema = z.strictObject({
  providers: z.array(internalProvider).refine((providers) =>
    new Set(providers.map(({ key }) => key)).size === providers.length)
});

export type InternalProvider = z.infer<typeof internalProvider>;

export interface InternalProviders {
  list(signal: AbortSignal): Promise<InternalProvider[]>;
  exposure(provider: InternalProvider): ToolExposureAdapter;
}

export function supportsPolicy(provider: InternalProvider, policy: Exposure['policy']): boolean {
  const groups = Object.values(policy.groups);
  return provider.modes.includes(policy.mode) && (provider.group_overrides || groups.length === 0)
    && groups.every((group) => provider.modes.includes(group.mode));
}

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
export const exposureResponseSchema = z.strictObject({ exposure: exposureSchema });
export const setToolExposureSchema = z.strictObject({
  operation: z.literal('set_tool_exposure'), expected_revision: revision, policy
});
export const exposureConflictSchema = z.strictObject({
  detail: z.strictObject({ code: z.literal('tool_exposure_revision_conflict'), current: exposureSchema })
});
export const exposureRejectionSchema = z.strictObject({
  detail: z.strictObject({ code: z.enum(['direct_tools_required', 'unknown_group', 'group_instance_changed', 'deployment_default_required']) })
});

export type Exposure = z.infer<typeof exposureSchema>;
export type ExposureMode = z.infer<typeof rule>['mode'];
export type SetToolExposure = z.infer<typeof setToolExposureSchema>;

export interface ToolExposureAdapter {
  read(signal: AbortSignal): Promise<Exposure>;
  save(command: SetToolExposure, signal: AbortSignal, groupInstance: string): Promise<Exposure>;
}

export class ToolExposureConflictError extends Error {
  constructor(readonly current: Exposure) {
    super('Tool exposure changed');
  }
}

export class ToolExposureRejectedError extends Error {
  constructor(readonly code: z.infer<typeof exposureRejectionSchema>['detail']['code']) {
    super(code);
  }
}
