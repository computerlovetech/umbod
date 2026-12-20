import type { ExposureMode } from '#lib/admin/tool-exposure.js';

export const modeLabels: Record<ExposureMode, string> = {
  direct: 'Direct',
  deferred: 'Deferred',
  code_mode: 'Code Mode'
};
type ModeOption = { value: ExposureMode; label: string };

export function supportedModes(modes?: readonly ExposureMode[]): readonly ModeOption[] {
  return (Object.keys(modeLabels) as ExposureMode[])
    .filter((value) => !modes || modes.includes(value))
    .map((value) => ({ value, label: modeLabels[value] }));
}
