export const browserAssistants = [
  { id: 'claude', label: 'Claude', icon: '/icons/anthropic.svg', artifact: 'claude/plugin.zip', downloadLabel: 'Download Claude plugin' },
  { id: 'chatgpt', label: 'ChatGPT', icon: '/icons/openai.svg', artifact: 'chatgpt/skill.zip', downloadLabel: 'Download ChatGPT skill' }
] as const;

type BrowserAssistant = typeof browserAssistants[number];

const browserSteps = [
  { id: 'assistant', label: 'Assistant', heading: 'Choose your assistant' },
  { id: 'install', label: 'Download and install', heading: 'Download and install' }
] as const;

type BrowserStep = typeof browserSteps[number];
type BrowserStepId = BrowserStep['id'];

export class BrowserInstallationWizardState {
  readonly steps = browserSteps;
  #step = $state.raw<BrowserStep>(browserSteps[0]);
  #assistant = $state.raw<BrowserAssistant>();

  get step(): BrowserStep {
    return this.#step;
  }

  get stepNumber(): number {
    return this.steps.indexOf(this.#step) + 1;
  }

  get assistant(): BrowserAssistant | undefined {
    return this.#assistant;
  }

  get summary(): Readonly<Partial<Record<BrowserStepId, string>>> {
    return { assistant: this.#assistant?.label };
  }

  select(assistant: BrowserAssistant): void {
    this.#assistant = assistant;
  }

  canOpen = (id: BrowserStepId): boolean => id === 'assistant' || this.#assistant !== undefined;

  goTo = (id: BrowserStepId): void => {
    if (this.canOpen(id)) this.#step = id === 'assistant' ? browserSteps[0] : browserSteps[1];
  };

  back = (): void => this.goTo('assistant');
  continue = (): void => this.goTo('install');
}
