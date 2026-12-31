import type { Transport, TransportRequest } from './infrastructure/transport';

export class RecordingTransport implements Transport {
  readonly requests: TransportRequest<unknown>[] = [];

  constructor(private readonly responses: readonly unknown[]) {}

  async request<T>(request: TransportRequest<T>): Promise<T> {
    const response = this.responses[this.requests.length];
    this.requests.push(request);
    if (request.requestBody?.kind === 'json') await request.requestBody.schema.parseAsync(request.requestBody.value);
    return request.outputSchema ? request.outputSchema.parseAsync(response) : undefined as T;
  }
}
