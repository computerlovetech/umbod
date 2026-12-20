import type { Attachment } from 'svelte/attachments';
import { nativeDialog } from '#lib/components/shared/dialogs/native-dialog.js';

export function detailDialog(back: () => void): Attachment<HTMLDialogElement> {
  const open = nativeDialog(back);
  return (dialog): (() => void) => {
    const trigger = dialog.ownerDocument.activeElement;
    const close = open(dialog);
    return (): void => {
      close?.();
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({ preventScroll: true });
    };
  };
}
