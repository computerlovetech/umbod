import { HttpError } from '#lib/admin/infrastructure/transport.js';
import type { z } from 'zod';
import { sdkRevisionConflictSchema, type SdkRevisionReport } from '#lib/admin/sdk-connectors/domain/revision.js';
import { sdkAccessFailure, type SdkAccessFailure } from './sdk-runtime-feedback.js';

export const revisionSchemaWarning = 'Clients can refresh the tool definition, but existing workflows may need updates.';

export function shortRevision(id: string): string {
  return id.slice(0, 8);
}

type RevisionConflictCode = z.infer<typeof sdkRevisionConflictSchema>['detail']['code'];
const revisionConflicts = {
  sdk_active_revision_changed: 'stale',
  sdk_candidate_already_active: 'already_active',
  sdk_revision_apply_not_eligible: 'not_eligible',
  sdk_revision_apply_state_changed: 'stale',
  sdk_drafts_disabled: 'drafts_disabled',
  sdk_revision_apply_ask_policy: 'ask_policy'
} as const satisfies Record<RevisionConflictCode, string>;

export type RevisionRefreshFailure = (typeof revisionConflicts)[RevisionConflictCode] | 'conflict' | 'missing';
export type RevisionFailure = SdkAccessFailure | RevisionRefreshFailure | 'invalid' | 'unavailable';

export function revisionFailure(error: unknown): RevisionFailure {
  const access = sdkAccessFailure(error);
  if (access) return access;
  if (error instanceof HttpError) {
    if (error.status === 409) {
      const conflict = sdkRevisionConflictSchema.safeParse(error.body);
      return conflict.success ? revisionConflicts[conflict.data.detail.code] : 'conflict';
    }
    if (error.status === 404) return 'missing';
    if (error.status === 422) return 'invalid';
  }
  return 'unavailable';
}

export const revisionFailureCopy: Record<RevisionFailure, string> = {
  expired: 'Sign in again to review SDK connector revisions.',
  denied: 'You do not have permission to review SDK connector revisions.',
  stale: 'The active revision or connector state changed. Inspect the current revision again.',
  already_active: 'That revision was already active. Inspect any newer revision before applying it.',
  not_eligible: 'Only published, ready connectors can switch revisions. Check publication and runtime status before trying again.',
  drafts_disabled: 'SDK connector authoring is disabled. Enable it in system settings before reviewing revisions.',
  ask_policy: 'Switching revisions is blocked while any tool uses Ask. Review the tool invocation policies before trying again.',
  conflict: 'The revision request was blocked. Check the connector’s current status before trying again.',
  missing: 'The requested revision is no longer available. Inspect the current revision again.',
  invalid: 'The candidate revision could not be validated. Save a valid revision before applying.',
  unavailable: 'Revision information is unavailable.'
};

type BlockerCode = SdkRevisionReport['blockers'][number]['code'];
export const revisionBlockerCopy: Record<BlockerCode, string> = {
  connector_identity_changed: 'The connector identity changes.',
  operation_set_changed: 'The candidate removes or renames existing capabilities. A revision must keep all existing names and resource URIs.',
  unsupported_candidate_manifest: 'The candidate has unsupported connector metadata.',
  unsupported_baseline_configuration_schema: 'The active configuration schema is unsupported.',
  unsupported_candidate_configuration_schema: 'The candidate configuration schema is unsupported.',
  unsupported_candidate_runtime_configuration_schema: 'The candidate configuration schema is unsupported by the runtime.',
  unsaved_configuration: 'There is no saved configuration to retain.',
  saved_configuration_rejected: 'The candidate cannot keep the saved configuration unchanged.',
  unsupported_operation_name: 'This tool name is unsupported.',
  unsupported_input_schema: 'This tool has an unsupported input schema.',
  unsupported_output_schema: 'This tool has an unsupported output schema.',
  ask_policy: 'This tool uses the Ask invocation policy.'
};

type Retention = SdkRevisionReport['configuration']['saved_configuration'];
const retentionCopy: Record<Retention, string> = {
  not_required: 'The configuration schema is unchanged.',
  retained: 'The configuration schema changed. Saved values can be retained unchanged.',
  unsaved: 'The configuration schema changed and no configuration has been saved.',
  rejected: 'The configuration schema changed and the saved values cannot be retained unchanged.',
  not_checkable: 'Retention of the saved configuration could not be checked.'
};

export function configurationRetentionCopy(configuration: SdkRevisionReport['configuration']): string {
  if (!configuration.schema_changed && configuration.saved_configuration === 'rejected') {
    return 'The configuration schema is unchanged, but the saved values do not match it.';
  }
  return retentionCopy[configuration.saved_configuration];
}
