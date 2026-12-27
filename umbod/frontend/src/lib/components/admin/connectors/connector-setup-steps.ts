export const connectorSetupTypeStep = 'Type';

export const connectorSetupBranchSteps = {
  mcp: ['Source', 'Endpoint', 'Access', 'Configure'],
  sdk: ['Choose connector', 'Configure']
} as const;

export function connectorSetupSteps(
  branch: keyof typeof connectorSetupBranchSteps,
  includesType: boolean
): readonly string[] {
  const steps = connectorSetupBranchSteps[branch];
  return includesType ? [connectorSetupTypeStep, ...steps] : steps;
}
