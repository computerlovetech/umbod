import { z } from 'zod';

const keys = {
  filesystem: 'require_mcp_file_deletion_approval',
  'filesystem-mcp': 'enabled',
  'portable-connectors': 'enabled'
} as const;

export type SettingNamespace = keyof typeof keys;

const revision = z.string().min(1);
const target = z.object({
  schema: z.object({ type: z.literal('boolean') }),
  value: z.boolean(),
  source: z.enum(['admin_override', 'deployment_default', 'built_in_default']),
  available_actions: z.array(z.string())
});

export type BooleanSetting = Readonly<Pick<z.infer<typeof target>, 'value' | 'source'> & {
  revision: string;
  canSet: boolean;
  canReset: boolean;
}>;

export function settingResponse(namespace: SettingNamespace): z.ZodType<BooleanSetting> {
  const matching = z.preprocess((entries: unknown): unknown => {
    if (!Array.isArray(entries)) return entries;
    return entries.filter((entry: unknown) =>
      typeof entry === 'object' && entry !== null && 'key' in entry && entry.key === keys[namespace]
    );
  }, z.tuple([target]));
  return z.object({ namespace: z.literal(namespace), revision, settings: matching })
    .transform(({ revision, settings: [setting] }): BooleanSetting => ({
      revision,
      value: setting.value,
      source: setting.source,
      canSet: setting.available_actions.includes('set'),
      canReset: namespace === 'filesystem' && setting.available_actions.includes('reset')
    }));
}

const set = z.strictObject({ operation: z.literal('set'), value: z.boolean() });
const reset = z.strictObject({ operation: z.literal('reset') });
export type SettingDraft = Readonly<{ revision: string } & (z.infer<typeof set> | z.infer<typeof reset>)>;

export function settingPatch(namespace: SettingNamespace): z.ZodType {
  const key = z.literal(keys[namespace]);
  const operation = namespace === 'filesystem'
    ? z.discriminatedUnion('operation', [set.extend({ key }), reset.extend({ key })])
    : set.extend({ key });
  return z.strictObject({ expected_revision: revision, operations: z.tuple([operation]) });
}

export function patchBody(namespace: SettingNamespace, draft: SettingDraft): unknown {
  const { revision, ...operation } = draft;
  return { expected_revision: revision, operations: [{ ...operation, key: keys[namespace] }] };
}

export const revisionConflict = z.object({ detail: z.object({ code: z.literal('revision_conflict') }) });
