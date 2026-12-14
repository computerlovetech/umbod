export const httpAuthenticationLabels = {
  none: 'No authentication',
  bearer: 'Bearer token',
  header_token: 'Header token'
} as const;

export const httpAuthenticationOptions = [
  { value: 'none', label: httpAuthenticationLabels.none },
  { value: 'bearer', label: httpAuthenticationLabels.bearer }
];

export type HttpSetupProposal = Readonly<{
  connectorName: string;
  connectorId: string;
  revisionId: string;
  hasTargets: boolean;
}>;

export const setupAttentionMessages = {
  cancelled: 'This setup was cancelled. No further action is needed.',
  expired: 'This link expired. Ask the agent to check the connector before preparing a new link.',
  revision_changed: 'The connector revision changed. Ask the agent to check the current revision before preparing a new link.',
  configuration_changed: 'The connector configuration changed. Ask the agent to check the current settings before preparing a new link.',
  binding_changed: 'The connection settings changed. Review them in Administration before requesting a new link.',
  connector_unavailable: 'The connector is no longer available for setup. Ask the agent to check its current state.'
};

export type HttpSetupStatus =
  | { kind: 'loading' | 'saving' | 'cancelling' | 'checking' | 'opening' | 'unavailable' | 'retry' }
  | { kind: 'needs_attention'; reason: keyof typeof setupAttentionMessages };
