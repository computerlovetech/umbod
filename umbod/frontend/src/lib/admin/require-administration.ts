import { error } from '@sveltejs/kit';
import type { HeaderAccountIdentityState } from '#lib/header/accountIdentity.js';
import { workspaceApi } from '#lib/workspace/infrastructure/workspace-api.js';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import { workspaceAccountIdentity } from '#lib/workspace/profile-identity.js';

export async function requireAdministration({ fetch }: { fetch: typeof globalThis.fetch }): Promise<{ accountIdentity: HeaderAccountIdentityState }> {
  try {
    const profile = await workspaceApi(fetch).profile.get();
    if (!profile.capabilities.administration) error(403, 'You do not have permission to access this administration area. Contact your administrator.');
    return { accountIdentity: workspaceAccountIdentity(profile) };
  } catch (cause) {
    if (cause instanceof AuthenticationRequiredError) error(401, 'Your sign-in was not accepted by the API. Sign in again or contact your administrator.');
    if (cause instanceof HttpError) {
      if (cause.status === 403) error(403, 'You do not have permission to access this administration area. Contact your administrator.');
      error(cause.status, cause.statusText);
    }
    throw cause;
  }
}
