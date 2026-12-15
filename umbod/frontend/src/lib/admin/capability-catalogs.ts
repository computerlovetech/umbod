import { z } from 'zod';

const activationStatusSchema = z.enum(['enabled', 'disabled']);

const promptArgumentSchema = z.object({
  name: z.string(),
  description: z.string(),
  required: z.boolean()
}).strict();

export const promptSchema = z.object({
  name: z.string(),
  description: z.string(),
  arguments: z.array(promptArgumentSchema),
  activation_status: activationStatusSchema
}).strict();

export const resourceWireSchema = z.object({
  kind: z.enum(['resource', 'resource_template']),
  name: z.string(),
  description: z.string(),
  uri: z.string(),
  activation_status: activationStatusSchema
}).strict();

type CatalogResource = {
  name: string;
  description: string;
  activationStatus: CapabilityActivationStatus;
} & (
  | { kind: 'resource'; uri: string }
  | { kind: 'resource_template'; uriTemplate: string }
);

export type PromptCatalog = {
  prompts: z.infer<typeof promptSchema>[];
};
export type ResourceCatalog = {
  resources: CatalogResource[];
};

export function mapResourceCatalog(resources: z.infer<typeof resourceWireSchema>[]): ResourceCatalog {
  return {
    resources: resources.map((resource) =>
      resource.kind === 'resource'
        ? {
            kind: 'resource' as const,
            name: resource.name,
            description: resource.description,
            uri: resource.uri,
            activationStatus: resource.activation_status
          }
        : {
            kind: 'resource_template' as const,
            name: resource.name,
            description: resource.description,
            uriTemplate: resource.uri,
            activationStatus: resource.activation_status
          }
    )
  };
}

export type CapabilityActivationStatus = z.infer<typeof activationStatusSchema>;

export function resourceActivationKey(
  kind: 'resource' | 'resource_template',
  resourceId: string
): string {
  return `${kind}:${resourceId}`;
}

export function emptyPromptCatalog(): PromptCatalog {
  return { prompts: [] };
}

export function emptyResourceCatalog(): ResourceCatalog {
  return { resources: [] };
}
