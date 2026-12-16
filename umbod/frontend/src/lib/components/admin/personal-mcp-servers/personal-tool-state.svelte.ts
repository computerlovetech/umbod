import { ToolCatalogState } from '#lib/components/admin/tools/tool-catalog-state.svelte.js';
import { SvelteMap } from 'svelte/reactivity';
import { AuthenticationRequiredError, HttpError } from '#lib/admin/infrastructure/transport.js';
import type { PersonalToolAdministration } from '#lib/admin/personal-mcp-servers/tool-administration.js';
import { personalToolChangeLimit, type PersonalToolCandidate, type PersonalToolChanges, type PersonalToolPolicy } from '#lib/admin/personal-mcp-servers/domain/tools.js';

type Operation = PersonalToolChanges['operations'][number];

function groupTools(candidates: PersonalToolCandidate[]): Map<string, PersonalToolCandidate[]> {
  const groups = new SvelteMap<string, PersonalToolCandidate[]>();
  for (const item of candidates) {
    const name = item.contract.identity.downstream_name;
    const revisions = groups.get(name) ?? [];
    revisions.push(item);
    groups.set(name, revisions);
  }
  return groups;
}

export class PersonalToolState {
  private policy = $state.raw<PersonalToolPolicy | null>(null);
  private changes = new SvelteMap<string, Operation>();
  private disposed = false;
  private groups = $derived(groupTools(this.policy?.candidates ?? []));
  private request = $state<'loading' | 'saving' | null>(null);
  private error = $state('');
  readonly pending = $derived(this.request !== null);
  readonly dirty = $derived(this.changes.size > 0);
  private readonly atLimit = $derived(this.changes.size >= personalToolChangeLimit);
  readonly message = $derived.by(() => {
    if (this.error) return this.error;
    if (this.request === 'saving') return 'Saving tool changes';
    if (this.atLimit) return `Save the ${personalToolChangeLimit} staged changes before editing more tools.`;
    return this.dirty ? 'Unsaved tool changes' : 'All tool changes saved';
  });
  readonly failure = $derived(this.error);
  readonly loaded = $derived(this.policy !== null);
  readonly tools = $derived(Array.from(this.groups, ([name, candidates]) => {
    const active = candidates.find((candidate) => candidate.activation_status === 'enabled');
    const change = this.changes.get(name);
    const revisions = candidates.map((candidate) => {
      const current = candidate === active;
      const enabled = change ? change.fingerprint === candidate.fingerprint && change.activation_status === 'enabled' : current;
      const status = current ? 'Active' : active ? 'Pending' : 'Disabled';
      const label = candidates.length === 1 ? name : `${name} revision ${candidate.fingerprint}`;
      return {
        ...candidate, status,
        change: enabled === current ? '' : enabled ? 'Will activate' : 'Will deactivate',
        toggle: { name: label, activation_status: enabled ? 'enabled' : 'disabled' } as const
      };
    });
    const selected = revisions.find((item) => item.toggle.activation_status === 'enabled');
    const contract = (selected ?? active ?? candidates[0]).contract;
    return {
      name, revisions, title: contract.title, description: contract.description,
      activation_status: selected ? 'enabled' as const : 'disabled' as const,
      input_schema: contract.input_schema,
      output_schema: contract.output_schema_status === 'present' ? contract.output_schema : null,
      searchTerms: candidates.flatMap((item) => [item.contract.title, item.contract.description])
    };
  }));
  readonly listing = new ToolCatalogState(() => this.tools);

  constructor(
    private readonly api: PersonalToolAdministration,
    private readonly id: string,
    private readonly accessLost: () => void
  ) {}

  dispose = (): void => { this.disposed = true; };

  canEdit = (name: string): boolean => !this.pending && !this.error && (!this.atLimit || this.changes.has(name));

  toggle = (name: string, fingerprint: string, status: Operation['activation_status']): void => {
    if (this.disposed || !this.canEdit(name)) return;
    const candidates = this.groups.get(name);
    if (!candidates?.some((candidate) => candidate.fingerprint === fingerprint)) return;
    const active = candidates.find((candidate) => candidate.activation_status === 'enabled');
    const next = status === 'enabled' ? fingerprint : undefined;
    if (next === active?.fingerprint) this.changes.delete(name);
    else this.changes.set(name, { capability_key: name, fingerprint: next ?? active!.fingerprint, activation_status: status });
  };

  load = async (): Promise<void> => {
    if (this.pending || this.disposed || (this.dirty && !this.error)) return;
    await this.run('loading', () => this.api.get(this.id));
  };

  save = async (): Promise<void> => {
    if (this.pending || this.disposed || !this.policy || !this.dirty || this.error) return;
    const changes = { expected_revision: this.policy.revision, operations: Array.from(this.changes.values()) };
    await this.run('saving', () => this.api.update(this.id, changes));
  };

  private async run(request: 'loading' | 'saving', operation: () => Promise<PersonalToolPolicy>): Promise<void> {
    this.request = request;
    this.error = '';
    try {
      const result = await operation();
      if (this.disposed) return;
      this.policy = result;
      this.changes.clear();
    } catch (error) {
      if (this.disposed) return;
      if (error instanceof AuthenticationRequiredError || error instanceof HttpError && [401, 403].includes(error.status)) {
        this.policy = null;
        this.accessLost();
        return;
      }
      this.error = request === 'loading' ? 'Could not load tools.'
        : error instanceof HttpError && error.status === 409 ? 'Tools changed. Reload and review the current revisions.'
        : 'Could not confirm tool changes. Reload to check the saved settings.';
    } finally {
      if (!this.disposed) this.request = null;
    }
  }
}
