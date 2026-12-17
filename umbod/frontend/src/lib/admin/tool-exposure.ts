import { z } from 'zod';

const rule = z.strictObject({
  mode: z.enum(['direct', 'deferred', 'code_mode'])
});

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
  detail: z.strictObject({ code: z.enum(['direct_tools_required', 'unknown_group']) })
});

export type Exposure = z.infer<typeof exposureSchema>;
export type ExposureMode = z.infer<typeof rule>['mode'];
export type SetToolExposure = z.infer<typeof setToolExposureSchema>;

export interface ToolExposureAdapter {
  read(signal: AbortSignal): Promise<Exposure>;
  save(command: SetToolExposure, signal: AbortSignal): Promise<Exposure>;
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
