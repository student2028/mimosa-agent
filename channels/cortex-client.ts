export interface CortexStreamDelta {
  content?: string;
  replace_content?: string;
}

export interface CortexStreamEvent {
  cascade_id?: string;
  choices?: Array<{
    delta?: CortexStreamDelta;
  }>;
}

export interface CortexStreamResult {
  cascadeId: string | null;
  content: string;
}

export interface CortexApiClientOptions {
  apiBase: string;
  fetchImpl?: typeof fetch;
}

export interface StreamChatCompletionOptions {
  onEvent?: (event: { raw: CortexStreamEvent; delta?: CortexStreamDelta }) => void;
}

export class CortexApiClient {
  private readonly apiBase: string;
  private readonly fetchImpl: typeof fetch;
  private authToken: string | null = null;
  private authTokenFetchedAt = 0;

  constructor(options: CortexApiClientOptions) {
    this.apiBase = options.apiBase.replace(/\/+$/, "");
    this.fetchImpl = options.fetchImpl ?? fetch;
  }

  private async getAuthToken(): Promise<string | null> {
    const now = Date.now();
    if (this.authToken && now - this.authTokenFetchedAt < 60 * 60 * 1000) {
      return this.authToken;
    }

    const response = await this.fetchImpl(`${this.apiBase}/v1/auth/token`);
    if (!response.ok) {
      return null;
    }

    const payload = (await response.json()) as { token?: string };
    this.authToken = payload.token ?? null;
    this.authTokenFetchedAt = now;
    return this.authToken;
  }

  async fetchWithAuth(url: string, init?: RequestInit): Promise<Response> {
    const token = await this.getAuthToken();
    const headers = new Headers(init?.headers);
    if (token) {
      headers.set("Authorization", `Bearer ${token}`);
    }

    return this.fetchImpl(url, {
      ...init,
      headers,
    });
  }

  async *streamChatCompletionEvents(
    body: Record<string, unknown>
  ): AsyncGenerator<{ raw: CortexStreamEvent; delta?: CortexStreamDelta }, void, void> {
    const response = await this.fetchWithAuth(`${this.apiBase}/v1/chat/completions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });

    if (!response.ok) {
      throw new Error(`Cortex API error: ${response.status} ${response.statusText}`);
    }

    const reader = response.body?.getReader();
    if (!reader) {
      throw new Error("No response body");
    }

    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }

      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";

      for (const line of lines) {
        if (!line.startsWith("data: ")) {
          continue;
        }

        const payload = line.slice(6).trim();
        if (!payload || payload === "[DONE]") {
          continue;
        }

        const raw = JSON.parse(payload) as CortexStreamEvent;
        yield { raw, delta: raw.choices?.[0]?.delta };
      }
    }
  }

  async streamChatCompletion(
    body: Record<string, unknown>,
    options: StreamChatCompletionOptions = {}
  ): Promise<CortexStreamResult> {
    let cascadeId: string | null = null;
    let content = "";

    for await (const event of this.streamChatCompletionEvents(body)) {
      if (!cascadeId && event.raw.cascade_id) {
        cascadeId = event.raw.cascade_id;
      }

      if (event.delta?.replace_content !== undefined) {
        content = event.delta.replace_content;
      } else if (event.delta?.content) {
        content += event.delta.content;
      }

      options.onEvent?.(event);
    }

    return { cascadeId, content };
  }
}
