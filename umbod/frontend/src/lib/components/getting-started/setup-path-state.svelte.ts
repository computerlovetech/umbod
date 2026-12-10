export type SetupPath = 'desktop' | 'browser';

export class SetupPathState {
  #selected = $state<SetupPath>('desktop');

  get selected(): SetupPath {
    return this.#selected;
  }

  select(path: SetupPath): void {
    this.#selected = path;
  }
}
