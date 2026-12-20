export const connectorSetupTypeStep = 'Type';

export const connectorSetupBranchSteps = {
  native: ['Choose connector', 'Configure', 'Review & save'],
  mcp: ['Source', 'Endpoint', 'Access', 'Configure'],
  portable: ['Choose connector', 'Configure']
} as const;

export function connectorSetupSteps(
  branch: keyof typeof connectorSetupBranchSteps,
  includesType: boolean
): readonly string[] {
  const steps = connectorSetupBranchSteps[branch];
  return includesType ? [connectorSetupTypeStep, ...steps] : steps;
}
