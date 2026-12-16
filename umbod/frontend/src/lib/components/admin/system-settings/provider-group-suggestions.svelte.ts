import type { IdentityGroupDirectory } from '#lib/identity-directory/port.js';
import type { SelectOption } from '#lib/components/primitives/selection/select-state.svelte.js';

type LookupView = Readonly<{ options: readonly Readonly<SelectOption>[]; emptyMessage: string; status?: string }>;
const empty: LookupView = { options: [], emptyMessage: 'No observed groups found.' };

export class ProviderGroupSuggestions {
  #lookup = $state.raw<LookupView>(empty);

  constructor(
    private readonly directory: IdentityGroupDirectory,
    private readonly handleAccessLoss: (error: unknown) => boolean
  ) {}

  get view(): LookupView { return this.#lookup; }

  search = (query: string): void => {
    void this.#load(query);
  };

  close = (): void => {
    this.#lookup = empty;
  };

  async #load(query: string): Promise<void> {
    const pending: LookupView = { ...empty, emptyMessage: 'Loading observed groups…' };
    this.#lookup = pending;
    try {
      const { groups, has_more } = await this.directory.list({ query, limit: 50 });
      if (this.#lookup !== pending) return;
      const values = [...new Set(groups.map(({ value }): string => value))];
      const options = values.map((value): SelectOption => ({ value, label: value }));
      this.#lookup = { ...empty, options, status: has_more ? 'More groups match. Narrow your search.' : undefined };
    } catch (error) {
      if (this.#lookup !== pending) return;
      if (this.handleAccessLoss(error)) {
        this.close();
        return;
      }
      this.#lookup = { ...empty, emptyMessage: 'Could not load observed groups.' };
    }
  }
}
