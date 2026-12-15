export type ProposalAction = '' | '/approve' | '/cancel';

export function connectorProposalPath(id: string, action: ProposalAction = ''): string {
  return `/admin/connector-proposals/${encodeURIComponent(id)}${action}`;
}
