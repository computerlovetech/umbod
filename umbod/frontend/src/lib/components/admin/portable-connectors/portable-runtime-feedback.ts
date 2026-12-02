import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import { portableRuntimeEligibilityErrorSchema, type PortableRuntimeDiagnostic } from '#lib/admin/portable-connectors/domain/schemas.js';

export type PortableAccessFailure = 'expired' | 'denied';

const diagnosticCopy: Readonly<Record<PortableRuntimeDiagnostic, string>> = {
  ready: 'Runtime ready',
  not_configured: 'Runtime not configured',
  missing_http_authentication: 'HTTP authentication needs configuration',
  unchecked: 'Runtime configuration has not passed a check yet',
  rejected: 'Runtime configuration was rejected',
  unsupported_deployment: 'Runtime unsupported in this deployment',
  unsupported_inventory: 'Runtime unsupported for this tool inventory',
  pinned_source_unavailable: 'Pinned connector source unavailable',
  temporarily_unavailable: 'Runtime temporarily unavailable',
  preparation_failed: 'Could not prepare the runtime'
};

export function portableDiagnosticMessage(reason: PortableRuntimeDiagnostic): string {
  return diagnosticCopy[reason];
}

export function portableAccessFailure(error: unknown): PortableAccessFailure | undefined {
  if (error instanceof AuthenticationRequiredError || (error instanceof HttpError && error.status === 401)) return 'expired';
  return error instanceof HttpError && error.status === 403 ? 'denied' : undefined;
}

export function portableEligibilityMessage(error: unknown): string | undefined {
  if (!(error instanceof HttpError) || error.status !== 409) return undefined;
  const eligibility = portableRuntimeEligibilityErrorSchema.safeParse(error.body);
  return eligibility.success ? portableDiagnosticMessage(eligibility.data.detail.reason) : undefined;
}
