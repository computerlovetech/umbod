import type { Attachment } from 'svelte/attachments';

const hoverDelay = 150;
const leaveDelay = 100;
const viewportInset = 8;

class ButtonTooltip {
  private readonly controller = new AbortController();
  private readonly view: Window;
  private openTimer: number | undefined;
  private closeTimer: number | undefined;
  private pointerOnButton = false;
  private pointerOnTooltip = false;
  private keyboardFocus = false;
  private popup: HTMLElement | undefined;
  private openListeners: AbortController | undefined;

  constructor(private readonly button: HTMLButtonElement, private readonly id: string, view: Window) {
    this.view = view;
    const { signal } = this.controller;
    button.addEventListener('pointerenter', this.enterButton, { signal });
    button.addEventListener('pointerleave', this.leaveButton, { signal });
    button.addEventListener('focus', this.focus, { signal });
    button.addEventListener('blur', this.blur, { signal });
    button.addEventListener('pointerdown', this.dismiss, { signal });
    button.addEventListener('click', this.dismiss, { signal });
  }

  dispose = (): void => {
    this.dismiss();
    this.controller.abort();
  };

  private enterButton = (event: PointerEvent): void => {
    if (event.pointerType === 'touch') return;
    this.pointerOnButton = true;
    this.view.clearTimeout(this.closeTimer);
    if (this.popup || this.openTimer !== undefined) return;
    this.openTimer = this.view.setTimeout(this.show, hoverDelay);
    this.button.ownerDocument.addEventListener('keydown', this.escape, true);
  };

  private leaveButton = (): void => {
    this.pointerOnButton = false;
    this.closeIfInactive();
  };

  private enterTooltip = (): void => {
    this.pointerOnTooltip = true;
    this.view.clearTimeout(this.closeTimer);
  };

  private leaveTooltip = (): void => {
    this.pointerOnTooltip = false;
    this.closeIfInactive();
  };

  private focus = (): void => {
    if (!this.button.matches(':focus-visible')) return;
    this.keyboardFocus = true;
    this.show();
  };

  private blur = (): void => {
    this.keyboardFocus = false;
    if (!this.pointerOnButton && !this.pointerOnTooltip) this.hide();
  };

  private closeIfInactive(): void {
    if (this.pointerOnButton || this.pointerOnTooltip || this.keyboardFocus) return;
    if (!this.popup) {
      this.hide();
      return;
    }
    this.view.clearTimeout(this.closeTimer);
    this.closeTimer = this.view.setTimeout(this.hide, leaveDelay);
  }

  private escape = (event: KeyboardEvent): void => {
    if (event.key !== 'Escape') return;
    if (this.popup && event.target === this.button) {
      event.preventDefault();
      event.stopPropagation();
    }
    this.dismiss();
  };

  private show = (): void => {
    this.view.clearTimeout(this.openTimer);
    this.openTimer = undefined;
    this.view.clearTimeout(this.closeTimer);
    if (this.popup) return;
    const popup = this.button.ownerDocument.getElementById(this.id);
    if (!popup || this.button.disabled || !this.button.isConnected) {
      this.hide();
      return;
    }
    this.popup = popup;
    popup.hidden = false;
    popup.showPopover?.();
    this.position();
    this.openListeners = new AbortController();
    const { signal } = this.openListeners;
    this.button.ownerDocument.addEventListener('keydown', this.escape, true);
    popup.addEventListener('pointerenter', this.enterTooltip, { signal });
    popup.addEventListener('pointerleave', this.leaveTooltip, { signal });
    this.view.addEventListener('resize', this.position, { signal });
    this.view.addEventListener('scroll', this.position, { signal, capture: true });
    this.observeAnchorVisibility(signal);
  };

  private observeAnchorVisibility(signal: AbortSignal): void {
    if (typeof IntersectionObserver !== 'function') return;
    const observer = new IntersectionObserver((entries: IntersectionObserverEntry[]): void => {
      if (!signal.aborted && entries.some((entry): boolean => !entry.isIntersecting || entry.intersectionRatio === 0)) this.dismiss();
    });
    observer.observe(this.button);
    signal.addEventListener('abort', (): void => observer.disconnect(), { once: true });
  }

  private position = (): void => {
    if (!this.popup) return;
    const anchor = this.button.getBoundingClientRect();
    const { width, height } = this.popup.getBoundingClientRect();
    const preferredLeft = anchor.left + (anchor.width - width) / 2;
    const preferredTop = anchor.top - height >= viewportInset ? anchor.top - height : anchor.bottom;
    this.popup.style.left = `${Math.max(viewportInset, Math.min(preferredLeft, this.view.innerWidth - width - viewportInset))}px`;
    this.popup.style.top = `${Math.max(viewportInset, Math.min(preferredTop, this.view.innerHeight - height - viewportInset))}px`;
  };

  private hide = (): void => {
    this.view.clearTimeout(this.openTimer);
    this.view.clearTimeout(this.closeTimer);
    this.openTimer = undefined;
    this.button.ownerDocument.removeEventListener('keydown', this.escape, true);
    this.openListeners?.abort();
    this.openListeners = undefined;
    if (!this.popup) return;
    if (this.popup.isConnected) this.popup.hidePopover?.();
    this.popup.hidden = true;
    this.popup = undefined;
  };

  private dismiss = (): void => {
    this.pointerOnButton = false;
    this.pointerOnTooltip = false;
    this.keyboardFocus = false;
    this.hide();
  };
}

export function attachButtonTooltip(id: string): Attachment<HTMLButtonElement> {
  return (button: HTMLButtonElement): (() => void) | undefined => {
    const view = button.ownerDocument.defaultView;
    if (view) return new ButtonTooltip(button, id, view).dispose;
  };
}
