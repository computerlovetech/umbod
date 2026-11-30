import type { IdentityGroupDirectory } from '#lib/identity-directory/port.js';
import type { SelectOption } from '../shared/select-state.svelte';

type LookupView = Readonly<{ options: readonly Readonly<SelectOption>[]; emptyMessage: string; status?: string }>;
type Lookup = Readonly<{ rowId: number; view: LookupView }>;

const empty: LookupView = { options: [], emptyMessage: 'No observed groups found.' };

export class ProviderGroupSuggestions {
  #lookup = $state.raw<Lookup>();

  constructor(
    private readonly directory: IdentityGroupDirectory,
    private readonly handleAccessLoss: (error: unknown) => boolean
  ) {}

  forRow(rowId: number): LookupView {
    return this.#lookup?.rowId === rowId ? this.#lookup.view : empty;
  }

  search = (rowId: number, query: string): void => {
    void this.#load(rowId, query);
  };

  close = (rowId?: number): void => {
    if (rowId === undefined || this.#lookup?.rowId === rowId) this.#lookup = undefined;
  };

  async #load(rowId: number, query: string): Promise<void> {
    const pending: Lookup = { rowId, view: { ...empty, emptyMessage: 'Loading observed groups…' } };
    this.#lookup = pending;
    try {
      const { groups, has_more } = await this.directory.list({ query, limit: 50 });
      if (this.#lookup !== pending) return;
      const values = [...new Set(groups.map(({ value }): string => value))];
      const options = values.map((value): SelectOption => ({ value, label: value }));
      this.#lookup = {
        rowId,
        view: { ...empty, options, status: has_more ? 'More groups match. Narrow your search.' : undefined }
      };
    } catch (error) {
      if (this.#lookup !== pending) return;
      if (this.handleAccessLoss(error)) {
        this.close(rowId);
        return;
      }
      this.#lookup = { rowId, view: { ...empty, emptyMessage: 'Could not load observed groups.' } };
    }
  }
}
