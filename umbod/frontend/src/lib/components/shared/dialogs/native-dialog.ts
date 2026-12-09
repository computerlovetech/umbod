import type { Attachment } from 'svelte/attachments';

function initialDialogTarget(dialog: HTMLDialogElement, initialFocus: string): HTMLElement | undefined {
  const requested = dialog.querySelector<HTMLElement>(initialFocus);
  const title = dialog.querySelector<HTMLElement>('[data-dialog-title]');
  const close = dialog.querySelector<HTMLButtonElement>('button[data-dialog-close]:not(:disabled)');
  const buttons = Array.from(dialog.querySelectorAll<HTMLButtonElement>('button:not(:disabled)'));
  const action = buttons.find((button: HTMLButtonElement): boolean => !button.closest('header'));
  return requested ?? title ?? close ?? action ?? buttons[0];
}

export function openNativeDialog(dialog: HTMLDialogElement, initialFocus: string = '[data-dialog-cancel]'): void {
  const target = initialDialogTarget(dialog, initialFocus);
  const temporaryAutofocus = target && !target.hasAttribute('autofocus') ? target : undefined;
  temporaryAutofocus?.setAttribute('autofocus', '');
  try {
    dialog.showModal();
  } finally {
    temporaryAutofocus?.removeAttribute('autofocus');
  }
  if (target && dialog.ownerDocument.activeElement !== target) target.focus({ preventScroll: true });
}

export function nativeDialog(oncancel: () => void, canCancel: () => boolean = () => true, initialFocus: string = '[data-dialog-cancel]'): Attachment<HTMLDialogElement> {
  return (dialog: HTMLDialogElement): (() => void) => {
    const cancel = (event: Event): void => {
      event.preventDefault();
      if (!canCancel()) return;
      dialog.close();
      oncancel();
    };
    dialog.addEventListener('cancel', cancel);
    openNativeDialog(dialog, initialFocus);
    return (): void => {
      dialog.removeEventListener('cancel', cancel);
      if (dialog.open) dialog.close();
    };
  };
}
