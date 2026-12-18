export type ConnectorConfigurationFeedback = {
  message: string;
  tone: 'success' | 'warning' | 'error' | 'muted';
};

type DraftOwner = { id: string; configurationRevision?: string };

export class ConnectorConfigurationFormState {
  private pinned = $state<DraftOwner>();
  get revision(): string | undefined {
    return this.pinned ? this.pinned.configurationRevision : this.owner().configurationRevision;
  }

  get stale(): boolean {
    return Boolean(this.pinned && (
      this.pinned.id !== this.owner().id || this.pinned.configurationRevision !== this.owner().configurationRevision
    ));
  }

  currentSignature = $state('');
  checkedSignature = $state<string | null>(null);

  saveEnabled = $derived(!this.stale && this.currentSignature.length > 0 && this.currentSignature === this.checkedSignature);

  constructor(private readonly owner: () => DraftOwner) {}

  pinDraft = (): void => {
    const { id, configurationRevision } = this.owner();
    this.pinned ??= { id, configurationRevision };
  };

  replaceCurrentSignature = (signature: string): void => {
    this.currentSignature = signature;
  };

  markChecked = (signature: string): void => {
    this.checkedSignature = this.stale ? null : signature;
  };

  invalidateCheck = (): void => {
    this.checkedSignature = null;
  };

  feedback = (formStatus: string | undefined, errorMessage: string | undefined): ConnectorConfigurationFeedback => {
    if (this.stale) {
      return { message: 'Configuration changed. Reload before editing again.', tone: 'error' };
    }
    if (formStatus === 'check-valid' && this.saveEnabled) {
      return { message: 'Configuration check passed. You can save this configuration.', tone: 'success' };
    }

    if (formStatus === 'check-invalid') {
      return { message: errorMessage ?? 'Configuration check failed', tone: 'error' };
    }

    if (formStatus === 'failed') {
      return { message: errorMessage ?? 'Configuration could not be saved', tone: 'error' };
    }

    if (!this.saveEnabled) {
      return { message: 'Run configuration check before saving.', tone: 'warning' };
    }

    return { message: 'Configuration is ready to save.', tone: 'muted' };
  };
}
