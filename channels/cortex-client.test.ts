import assert from "node:assert/strict";
import test from "node:test";

import { CortexApiClient } from "./cortex-client.ts";

function makeSseResponse(chunks: string[]): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk));
      }
      controller.close();
    },
  });

  return new Response(stream, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

test("streamChatCompletion attaches auth token and accumulates SSE deltas", async () => {
  const calls: Array<{ url: string; headers?: HeadersInit }> = [];

  const fetchImpl: typeof fetch = async (input, init) => {
    const url = String(input);
    calls.push({ url, headers: init?.headers });

    if (url.endsWith("/v1/auth/token")) {
      return new Response(JSON.stringify({ token: "test-token" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }

    if (url.endsWith("/v1/chat/completions")) {
      return makeSseResponse([
        'data: {"cascade_id":"cas_123","choices":[{"delta":{"content":"Hello"}}]}\n',
        '\n',
        'data: {"choices":[{"delta":{"content":" world"}}]}\n',
        "\n",
        "data: [DONE]\n\n",
      ]);
    }

    throw new Error(`Unexpected fetch URL: ${url}`);
  };

  const client = new CortexApiClient({
    apiBase: "http://127.0.0.1:8000",
    fetchImpl,
  });

  const seen: string[] = [];
  const result = await client.streamChatCompletion(
    {
      messages: [{ role: "user", content: "hello" }],
      stream: true,
    },
    {
      onEvent(event) {
        if (event.delta?.content) {
          seen.push(event.delta.content);
        }
      },
    }
  );

  assert.equal(calls.length, 2);
  assert.equal(calls[0]?.url, "http://127.0.0.1:8000/v1/auth/token");
  assert.equal(calls[1]?.url, "http://127.0.0.1:8000/v1/chat/completions");

  const requestHeaders = new Headers(calls[1]?.headers);
  assert.equal(requestHeaders.get("Authorization"), "Bearer test-token");
  assert.equal(requestHeaders.get("Content-Type"), "application/json");

  assert.deepEqual(seen, ["Hello", " world"]);
  assert.equal(result.cascadeId, "cas_123");
  assert.equal(result.content, "Hello world");
});

test("streamChatCompletionEvents yields parsed SSE payloads across split chunks", async () => {
  const fetchImpl: typeof fetch = async (input) => {
    const url = String(input);

    if (url.endsWith("/v1/auth/token")) {
      return new Response(JSON.stringify({ token: "test-token" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }

    if (url.endsWith("/v1/chat/completions")) {
      return makeSseResponse([
        'data: {"cascade_id":"cas_split","choices":[{"delta":{"content":"Hel',
        'lo"}}]}\n\n',
        'data: {"choices":[{"delta":{"replace_content":"Hello, world"}}]}\n\n',
        "data: [DONE]\n\n",
      ]);
    }

    throw new Error(`Unexpected fetch URL: ${url}`);
  };

  const client = new CortexApiClient({
    apiBase: "http://127.0.0.1:8000",
    fetchImpl,
  });

  const events: Array<{ cascadeId?: string; content?: string; replaceContent?: string }> = [];
  for await (const event of client.streamChatCompletionEvents({
    messages: [{ role: "user", content: "hello" }],
    stream: true,
  })) {
    events.push({
      cascadeId: event.raw.cascade_id,
      content: event.delta?.content,
      replaceContent: event.delta?.replace_content,
    });
  }

  assert.deepEqual(events, [
    { cascadeId: "cas_split", content: "Hello", replaceContent: undefined },
    { cascadeId: undefined, content: undefined, replaceContent: "Hello, world" },
  ]);
});
