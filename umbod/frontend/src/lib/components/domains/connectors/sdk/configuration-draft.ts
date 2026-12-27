type SettingValue = string | boolean | number;

export type RuntimeField = Readonly<{
  name: string;
  label: string;
  type: 'string' | 'boolean' | 'integer' | 'number';
  required: boolean;
  choices: readonly SettingValue[];
  min_length?: number;
  max_length?: number;
  minimum?: number;
  maximum?: number;
}>;

export function acceptsSetting(field: RuntimeField, value: SettingValue): boolean {
  if (field.choices.length && !field.choices.includes(value)) return false;
  if (field.type === 'boolean') return typeof value === 'boolean';
  if (field.type === 'string') {
    if (typeof value !== 'string' || field.min_length === undefined || field.max_length === undefined) return false;
    const length = [...value].length;
    return field.min_length <= length && length <= field.max_length && !/[\r\n]/.test(value);
  }
  return typeof value === 'number' && (field.type === 'number' || Number.isSafeInteger(value)) &&
    value >= (field.minimum ?? -Infinity) && value <= (field.maximum ?? Infinity);
}

export interface ConfigurationFields {
  readonly fields: readonly RuntimeField[];
  value(field: RuntimeField): string | undefined;
  errorFor(field: RuntimeField): string | undefined;
  change(field: RuntimeField, value: string | undefined): void;
}

function decimalKey(text: string): string {
  const [mantissa, exponent] = text.toLowerCase().split('e');
  const [whole, fraction = ''] = mantissa.replace(/^-/, '').split('.');
  const digits = (whole + fraction).replace(/^0+/, '');
  if (!digits) return '0';
  const power = Number(exponent ?? 0) - fraction.length + digits.length;
  return `${digits.replace(/0+$/, '')}e${power}`;
}

function parseValue(field: RuntimeField, text: string): SettingValue | undefined {
  if (field.type === 'string') return text;
  if (field.type === 'boolean') return text === 'true' ? true : text === 'false' ? false : undefined;
  if (!/^-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(text)) return undefined;
  const number = Number(text);
  if (!Number.isFinite(number) || Object.is(number, -0) || (Number.isInteger(number) && !Number.isSafeInteger(number))) return undefined;
  return decimalKey(text) === decimalKey(String(number)) ? number : undefined;
}

function invalidMessage(field: RuntimeField, text: string): string {
  if (field.choices.length || field.type === 'boolean') return `Choose an option for ${field.label}.`;
  if (field.min_length !== undefined && [...text].length < field.min_length) return `${field.label} must have at least ${field.min_length} characters.`;
  if (field.max_length !== undefined && [...text].length > field.max_length) return `${field.label} must have at most ${field.max_length} characters.`;
  if (field.minimum !== undefined && Number(text) < field.minimum) return `${field.label} must be at least ${field.minimum}.`;
  if (field.maximum !== undefined && Number(text) > field.maximum) return `${field.label} must be at most ${field.maximum}.`;
  return `Enter a valid ${field.type === 'integer' ? 'whole number' : 'value'} for ${field.label}.`;
}

export class ConfigurationDraft {
  constructor(private readonly values: Readonly<Record<string, SettingValue>>) {}

  value(field: RuntimeField): string | undefined {
    if (Object.hasOwn(this.values, field.name)) return String(this.values[field.name]);
    return field.type === 'string' && field.required && !field.choices.length ? '' : undefined;
  }

  errorFor(field: RuntimeField): string | undefined {
    const text = this.value(field);
    if (text === undefined) return field.required ? `${field.label} is required.` : undefined;
    const value = parseValue(field, text);
    return value !== undefined && acceptsSetting(field, value) ? undefined : invalidMessage(field, text);
  }

  change(field: RuntimeField, value: string | undefined): ConfigurationDraft {
    if (value !== undefined) return new ConfigurationDraft({ ...this.values, [field.name]: value });
    const next = { ...this.values };
    delete next[field.name];
    return new ConfigurationDraft(next);
  }

  validate(fields: readonly RuntimeField[]): Record<string, SettingValue> | undefined {
    const values: Record<string, SettingValue> = {};
    for (const field of fields) {
      const text = this.value(field);
      if (text === undefined && !field.required) continue;
      const value = text === undefined ? undefined : parseValue(field, text);
      if (value === undefined || !acceptsSetting(field, value)) return undefined;
      values[field.name] = value;
    }
    return values;
  }
}
