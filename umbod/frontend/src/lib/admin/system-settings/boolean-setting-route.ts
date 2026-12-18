import type { Transport } from '../infrastructure/transport';
import type { BooleanSettingAdministration } from './boolean-setting-port';
import {
  patchBody, settingPatch, settingResponse,
  type BooleanSetting, type SettingDraft, type SettingNamespace
} from './domain/boolean-setting';

export class BooleanSettingRoute implements BooleanSettingAdministration {
  constructor(private readonly transport: Transport, private readonly namespace: SettingNamespace) {}

  get(signal: AbortSignal): Promise<BooleanSetting> {
    return this.transport.request({
      method: 'GET', path: `/admin/system-settings/${this.namespace}`, signal,
      outputSchema: settingResponse(this.namespace)
    });
  }

  update(draft: SettingDraft, signal: AbortSignal): Promise<BooleanSetting> {
    return this.transport.request({
      method: 'PATCH', path: `/admin/system-settings/${this.namespace}`, signal,
      requestBody: { kind: 'json', value: patchBody(this.namespace, draft), schema: settingPatch(this.namespace) },
      outputSchema: settingResponse(this.namespace)
    });
  }
}
