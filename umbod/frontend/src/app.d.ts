declare global {
  namespace App {
    interface PageState {
      pendingMcpSetup?: { setupId?: string };
    }
  }
}

export {};
