export class PortableCapabilityDescriptionSelection {
  connectorId = $state<string>();

  open = (connectorId: string): void => {
    this.connectorId = connectorId;
  };

  close = (): string | undefined => {
    const connectorId = this.connectorId;
    this.connectorId = undefined;
    return connectorId;
  };
}
