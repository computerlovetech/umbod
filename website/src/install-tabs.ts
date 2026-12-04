export function enableInstallTabs(tabList: HTMLElement): void {
  const tabs = Array.from(tabList.querySelectorAll<HTMLButtonElement>('button'));
  const panels = tabs.map((tab) => document.getElementById(tab.getAttribute('aria-controls') ?? ''));
  if (!tabs.length || panels.some((panel) => !panel)) return;

  function select(index: number): void {
    tabs.forEach((tab, position) => {
      const selected = position === index;
      tab.setAttribute('aria-selected', String(selected));
      tab.tabIndex = selected ? 0 : -1;
      panels[position]!.hidden = !selected;
    });
  }

  tabs.forEach((tab, index) => {
    const panel = panels[index]!;
    panel.setAttribute('role', 'tabpanel');
    panel.setAttribute('aria-labelledby', tab.id);
    panel.tabIndex = 0;

    tab.addEventListener('click', (): void => select(index));
    tab.addEventListener('keydown', (event: KeyboardEvent): void => {
      const destinations: Record<string, number> = {
        ArrowLeft: (index + tabs.length - 1) % tabs.length,
        ArrowRight: (index + 1) % tabs.length,
        Home: 0,
        End: tabs.length - 1,
      };
      if (!Object.hasOwn(destinations, event.key)) return;
      const next = destinations[event.key];
      event.preventDefault();
      select(next);
      tabs[next].focus();
    });
  });

  select(0);
  tabList.hidden = false;
}
