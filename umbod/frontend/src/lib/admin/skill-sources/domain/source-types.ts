import { z } from 'zod';

const nonblank = z.string().regex(/\S/);
const operations = z.enum(['validate', 'create', 'replace', 'delete', 'sync']);
const unsupportedConstraints = [
  '$ref', '$dynamicRef', 'allOf', 'anyOf', 'oneOf', 'not', 'if', 'then', 'else', 'dependentRequired',
  'dependentSchemas', 'dependencies', 'patternProperties', 'propertyNames', 'minProperties', 'maxProperties',
  'enum', 'const', 'pattern', 'format', 'minLength', 'maxLength', 'required', 'unevaluatedProperties'
];

function compatible(node: object, ...allowed: string[]): boolean {
  return unsupportedConstraints.every((key) => !Object.hasOwn(node, key) || allowed.includes(key));
}

const objectSchema = z.looseObject({
  type: z.literal('object'),
  additionalProperties: z.literal(false),
  required: z.array(nonblank)
});
const stringSchema = z.looseObject({ type: z.literal('string') });

function compatibleObject(node: z.infer<typeof objectSchema> & { properties: object }): boolean {
  return compatible(node, 'required') && node.required.length === Object.keys(node.properties).length;
}

function requires(...fields: string[]): (schema: { required: string[] }) => boolean {
  return ({ required }): boolean => fields.every((field) => required.includes(field));
}

const publicAccess = objectSchema.extend({
  properties: z.object({ type: stringSchema.extend({ const: z.literal('public') }) })
}).refine(requires('type')).transform((node) => ({
  type: node.properties.type.const, supported: compatibleObject(node) && compatible(node.properties.type, 'const')
}));

const appAccess = objectSchema.extend({
  properties: z.object({
    type: stringSchema.extend({ const: z.literal('github_app') }),
    connection_id: stringSchema.extend({ pattern: z.literal('^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$') })
  })
}).refine(requires('type', 'connection_id')).transform((node) => ({
  type: node.properties.type.const,
  supported: compatibleObject(node) && compatible(node.properties.type, 'const') && compatible(node.properties.connection_id, 'pattern')
}));

const futureAccessType = nonblank.refine((type): boolean => type !== 'public' && type !== 'github_app');
const otherAccess = z.object({
  properties: z.object({
    type: z.object({
      const: futureAccessType.optional(),
      enum: z.array(futureAccessType).min(1).optional()
    }).refine((schema): boolean => schema.const !== undefined || schema.enum !== undefined)
  })
}).transform(() => undefined);

const accessSchema = z.looseObject({
  type: z.literal('object').optional(),
  oneOf: z.array(z.union([publicAccess, appAccess, otherAccess]))
}).refine(({ oneOf }): boolean => oneOf.filter((choice) => choice?.type === 'public').length === 1
  && oneOf.filter((choice) => choice?.type === 'github_app').length === 1)
  .transform((node): boolean => compatible(node, 'oneOf') && !Object.hasOwn(node, 'properties')
    && !Object.hasOwn(node, 'additionalProperties') && node.oneOf.every((choice) => choice?.supported !== false));

const configurationSchema = objectSchema.extend({
  properties: z.object({
    repository_url: stringSchema.extend({ format: z.literal('uri'), maxLength: z.literal(256) }),
    ref: stringSchema.extend({ minLength: z.literal(1), maxLength: z.literal(255) }),
    directory: stringSchema.extend({ minLength: z.literal(1), maxLength: z.literal(1024) }),
    access: accessSchema
  })
}).refine(requires('repository_url', 'ref', 'directory', 'access')).transform((node): boolean => {
  const { repository_url, ref, directory, access } = node.properties;
  return compatibleObject(node) && compatible(repository_url, 'format', 'maxLength')
    && compatible(ref, 'minLength', 'maxLength') && compatible(directory, 'minLength', 'maxLength') && access;
});

const descriptor = z.object({
  type: z.literal('github'),
  supported_operations: z.array(nonblank).transform((names) => names.filter((name): name is z.infer<typeof operations> =>
    operations.safeParse(name).success)).readonly(),
  configuration_schema: configurationSchema
}).transform(({ type, supported_operations, configuration_schema }) => ({
  type, supported_operations, compatibleConfiguration: configuration_schema
}));

const unknownDescriptor = z.object({ type: nonblank.refine((type): boolean => type !== 'github') })
  .transform(() => undefined);

export const skillSourceTypesSchema = z.object({
  items: z.array(z.union([unknownDescriptor, descriptor]))
    .transform((items) => items.filter((item) => item !== undefined))
    .refine((items): boolean => items.length <= 1)
});

export type SkillSourceDescriptor = z.infer<typeof descriptor>;
