import type { PersonalOverview, SetupStatus } from '#lib/admin/personal-mcp-servers/domain/setup.js';

const compatibilityGuidance: Record<Extract<SetupStatus['state'], { status: 'failed' }>['reason'], string> = {
  resource_mismatch: 'The MCP endpoint must exactly match the server’s resource URL, including its path and trailing slash (/). Check whether a final / is required in Edit, then check again.',
  issuer_mismatch: 'The authorization provider does not match. Choose the correct provider in Edit.',
  ambiguous_issuer: 'The server lists multiple providers. Select an authorization provider in Edit.',
  pkce_s256_required: 'This provider does not support secure sign-in. Ask its administrator to update the server.',
  authorization_code_required: 'This provider does not support secure sign-in. Ask its administrator to update the server.',
  code_response_required: 'This provider does not support secure sign-in. Ask its administrator to update the server.',
  client_auth_required: 'The client authentication method is unsupported. Fix the OAuth application settings.',
  registration_unavailable: 'Automatic registration is unavailable. Use an existing client in Edit.',
  registration_contract_mismatch: 'The provider returned unsupported client settings. Review the configuration in Edit.',
  provider_rejected: 'The provider rejected this configuration. Review the settings in Edit.',
  invalid_response: 'The provider returned an unsupported response. Review the configuration in Edit.',
  unsupported: 'The provider does not support this configuration. Review the settings in Edit.',
  scope_mismatch: 'The provider returned different permissions. Review the requested permissions in settings.',
  timeout: 'The provider did not respond in time. Check its availability before checking again.',
  network_failure: 'The provider could not be reached. Check its availability before checking again.',
  unexpected_failure: 'The check could not complete. Check the provider before checking again.'
};

export function setupGuidance({ setup, outcome }: PersonalOverview): string {
  const state = setup?.state;
  if (state?.status === 'failed') return compatibilityGuidance[state.reason];
  if (state?.status === 'scope_mismatch') return compatibilityGuidance.scope_mismatch;
  if (state?.status === 'discovered') return 'Review the authorization provider in settings.';
  return outcome === 'unavailable' ? 'OAuth is disabled in this deployment.' : '';
}
