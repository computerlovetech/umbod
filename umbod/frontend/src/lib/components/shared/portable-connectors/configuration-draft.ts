export type RuntimeField = Readonly<{
  name: string;
  label: string;
  required: boolean;
  min_length: number;
  max_length: number;
  choices: readonly string[];
}>;

export interface ConfigurationFields {
  readonly fields: readonly RuntimeField[];
  value(field: RuntimeField): string | undefined;
  errorFor(field: RuntimeField): string | undefined;
  change(field: RuntimeField, value: string | undefined): void;
}

function fieldError(field: RuntimeField, value: string | undefined): string | undefined {
  if (value === undefined) return field.required ? `${field.label} is required.` : undefined;
  if (field.choices.length && !field.choices.includes(value)) return `Choose an option for ${field.label}.`;
  const length = [...value].length;
  if (length < field.min_length) return `${field.label} must have at least ${field.min_length} characters.`;
  if (length > field.max_length) return `${field.label} must have at most ${field.max_length} characters.`;
  return undefined;
}

export class ConfigurationDraft {
  constructor(private readonly values: Readonly<Record<string, string>>) {}

  value(field: RuntimeField): string | undefined {
    if (Object.hasOwn(this.values, field.name)) return this.values[field.name];
    return field.required && !field.choices.length ? '' : undefined;
  }

  errorFor(field: RuntimeField): string | undefined {
    return fieldError(field, this.value(field));
  }

  change(field: RuntimeField, value: string | undefined): ConfigurationDraft {
    if (value !== undefined) return new ConfigurationDraft({ ...this.values, [field.name]: value });
    const next = { ...this.values };
    delete next[field.name];
    return new ConfigurationDraft(next);
  }

  validate(fields: readonly RuntimeField[]): Record<string, string> | undefined {
    if (fields.some((field) => this.errorFor(field))) return undefined;
    return Object.fromEntries(fields.flatMap((field) => {
      const value = this.value(field);
      return value === undefined ? [] : [[field.name, value] as const];
    }));
  }
}
