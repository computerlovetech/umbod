export type ConnectorConfigurationFeedback = {
  message: string;
  tone: 'success' | 'error';
};

type DraftOwner = { id: string; configurationRevision?: string };

export class ConnectorConfigurationFormState {
  private pinned = $state<DraftOwner>();
  private dismissed = $state(false);
  reviewing = $state(false);

  constructor(private readonly owner: () => DraftOwner) {}

  get revision(): string | undefined {
    return this.pinned ? this.pinned.configurationRevision : this.owner().configurationRevision;
  }

  get stale(): boolean {
    return Boolean(this.pinned && (
      this.pinned.id !== this.owner().id || this.pinned.configurationRevision !== this.owner().configurationRevision
    ));
  }

  pinDraft = (): void => {
    const { id, configurationRevision } = this.owner();
    this.pinned ??= { id, configurationRevision };
  };

  edit = (): void => {
    this.pinDraft();
    this.reviewing = false;
    this.dismissed = true;
  };

  review = (): void => {
    this.pinDraft();
    this.reviewing = !this.stale;
    this.dismissed = true;
  };

  submitting = (): void => {
    this.dismissed = true;
  };

  complete = (status: string | null): void => {
    this.dismissed = false;
    if (status !== 'saved') this.reviewing = false;
  };

  feedback = (formStatus: string | undefined, errorMessage: string | undefined): ConnectorConfigurationFeedback | undefined => {
    if (this.stale) return { message: 'Configuration changed. Reload before editing again.', tone: 'error' };
    if (this.dismissed) return undefined;
    if (formStatus === 'check-valid') return { message: 'Configuration check passed.', tone: 'success' };
    if (formStatus === 'check-invalid') return { message: errorMessage ?? 'Configuration check failed', tone: 'error' };
    if (formStatus === 'failed') return { message: errorMessage ?? 'Configuration could not be saved', tone: 'error' };
    return undefined;
  };
}
