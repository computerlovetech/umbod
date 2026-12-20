export type ProposalAction = '' | '/approve' | '/cancel' | '/reprepare';

export function connectorProposalPath(id: string, action: ProposalAction = ''): string {
  return `/admin/connector-proposals/${encodeURIComponent(id)}${action}`;
}
