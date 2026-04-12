import assert from "node:assert/strict";
import * as fs from "node:fs/promises";
import * as os from "node:os";
import * as path from "node:path";
import test from "node:test";

import { ensureFetchPolyfill, startWeChatChannel } from "./wechat-channel.ts";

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

test("logs in before starting the bot when no wechat account is connected", async () => {
  const calls: string[] = [];
  let stopCalls = 0;

  const runtime = await startWeChatChannel({
    sdk: {
      isLoggedIn() {
        calls.push("isLoggedIn");
        return false;
      },
      async login() {
        calls.push("login");
        return "wx-account";
      },
      async start() {
        calls.push("start");
        return { sendMessage: async () => {} };
      },
      async createManagedBot() {
        calls.push("createManagedBot");
        return { sendMessage: async () => {} };
      },
    },
    cortexClient: {
      async streamChatCompletion() {
        return { cascadeId: null, content: "ok" };
      },
    },
    log(message) {
      calls.push(`log:${message}`);
    },
  });

  runtime.stop();
  stopCalls += 1;
  assert.ok(runtime.bot);
  assert.equal(stopCalls, 1);
  assert.deepEqual(calls.slice(0, 3), ["isLoggedIn", "log:[WeChatChannel] No active login, starting QR login...", "login"]);
  assert.ok(calls.includes("createManagedBot"));
  assert.ok(calls.includes("start"));
});

test("polyfills fetch globals when the runtime does not provide them", async () => {
  const originalFetch = globalThis.fetch;
  const originalHeaders = globalThis.Headers;
  const originalRequest = globalThis.Request;
  const originalResponse = globalThis.Response;

  try {
    (globalThis as typeof globalThis & {
      fetch?: typeof fetch;
      Headers?: typeof Headers;
      Request?: typeof Request;
      Response?: typeof Response;
    }).fetch = undefined;
    (globalThis as typeof globalThis & {
      Headers?: typeof Headers;
      Request?: typeof Request;
      Response?: typeof Response;
    }).Headers = undefined;
    (globalThis as typeof globalThis & {
      Request?: typeof Request;
      Response?: typeof Response;
    }).Request = undefined;
    (globalThis as typeof globalThis & {
      Response?: typeof Response;
    }).Response = undefined;

    await ensureFetchPolyfill();

    assert.equal(typeof globalThis.fetch, "function");
    assert.equal(typeof globalThis.Headers, "function");
    assert.equal(typeof globalThis.Request, "function");
    assert.equal(typeof globalThis.Response, "function");
  } finally {
    (globalThis as typeof globalThis & {
      fetch?: typeof fetch;
      Headers?: typeof Headers;
      Request?: typeof Request;
      Response?: typeof Response;
    }).fetch = originalFetch;
    (globalThis as typeof globalThis & {
      Headers?: typeof Headers;
      Request?: typeof Request;
      Response?: typeof Response;
    }).Headers = originalHeaders;
    (globalThis as typeof globalThis & {
      Request?: typeof Request;
      Response?: typeof Response;
    }).Request = originalRequest;
    (globalThis as typeof globalThis & {
      Response?: typeof Response;
    }).Response = originalResponse;
  }
});

test("skips login when already logged in and forwards abortSignal plus log to sdk.start", async () => {
  const calls: string[] = [];
  const controller = new AbortController();
  const log = (message: string) => {
    calls.push(`log:${message}`);
  };

  const runtime = await startWeChatChannel({
    sdk: {
      isLoggedIn() {
        calls.push("isLoggedIn");
        return true;
      },
      async login() {
        calls.push("login");
        return "wx-account";
      },
      async start(agent, opts) {
        calls.push("start");
        assert.ok(agent);
        assert.equal(opts?.abortSignal, controller.signal);
        assert.equal(opts?.log, log);
        return { sendMessage: async () => {} };
      },
      async createManagedBot() {
        calls.push("createManagedBot");
        return { sendMessage: async () => {} };
      },
    },
    cortexClient: {
      async streamChatCompletion() {
        return { cascadeId: null, content: "ok" };
      },
    },
    log,
    abortSignal: controller.signal,
  });

  runtime.stop();
  assert.ok(runtime.bot);
  assert.deepEqual(calls, [
    "isLoggedIn",
    "createManagedBot",
    "log:[WeChatChannel] Connecting Cortex to WeChat via http://127.0.0.1:8000",
    "start",
  ]);
});

test("builds a default CortexApiClient wired to CORTEX_API_BASE when no cortexClient is provided", async () => {
  const originalFetch = globalThis.fetch;
  const originalApiBase = process.env.CORTEX_API_BASE;
  const fetchCalls: string[] = [];
  process.env.CORTEX_API_BASE = "http://127.0.0.1:9123/";

  globalThis.fetch = (async (input) => {
    const url = String(input);
    fetchCalls.push(url);

    if (url === "http://127.0.0.1:9123/v1/auth/token") {
      return new Response(JSON.stringify({ token: "wx-token" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }

    if (url === "http://127.0.0.1:9123/v1/chat/completions") {
      return makeSseResponse([
        'data: {"cascade_id":"cas_live","choices":[{"delta":{"content":"pong"}}]}\n\n',
        "data: [DONE]\n\n",
      ]);
    }

    throw new Error(`Unexpected fetch URL: ${url}`);
  }) as typeof fetch;

  try {
    const runtime = await startWeChatChannel({
      sdk: {
        isLoggedIn() {
          return true;
        },
        async login() {
          throw new Error("login should not be called");
        },
        async start(agent) {
          const response = await agent.chat({
            conversationId: "wx-user-live",
            text: "ping",
          });

          assert.equal(response.text, "pong");
          return { sendMessage: async () => {} };
        },
        async createManagedBot() {
          return { sendMessage: async () => {} };
        },
      },
    });

    runtime.stop();
    assert.ok(runtime.bot);
    assert.deepEqual(fetchCalls, [
      "http://127.0.0.1:9123/v1/auth/token",
      "http://127.0.0.1:9123/v1/chat/completions",
    ]);
  } finally {
    globalThis.fetch = originalFetch;
    if (originalApiBase === undefined) {
      delete process.env.CORTEX_API_BASE;
    } else {
      process.env.CORTEX_API_BASE = originalApiBase;
    }
  }
});

test("falls back to the default Cortex API base and lets sdk.start failures bubble up", async () => {
  const originalFetch = globalThis.fetch;
  const originalApiBase = process.env.CORTEX_API_BASE;
  const fetchCalls: string[] = [];
  delete process.env.CORTEX_API_BASE;

  globalThis.fetch = (async (input) => {
    const url = String(input);
    fetchCalls.push(url);

    if (url === "http://127.0.0.1:8000/v1/auth/token") {
      return new Response(JSON.stringify({ token: "default-token" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }

    if (url === "http://127.0.0.1:8000/v1/chat/completions") {
      return makeSseResponse([
        'data: {"choices":[{"delta":{"content":"default"}}]}\n\n',
        "data: [DONE]\n\n",
      ]);
    }

    throw new Error(`Unexpected fetch URL: ${url}`);
  }) as typeof fetch;

  try {
    await assert.rejects(
      startWeChatChannel({
        sdk: {
          isLoggedIn() {
            return true;
          },
          async login() {
            throw new Error("login should not be called");
          },
          async start(agent) {
            const response = await agent.chat({
              conversationId: "wx-user-default",
              text: "hello",
            });

            assert.equal(response.text, "default");
            throw new Error("sdk-start-failed");
          },
          async createManagedBot() {
            return { sendMessage: async () => {} };
          },
        },
      }),
      /sdk-start-failed/
    );

    assert.deepEqual(fetchCalls, [
      "http://127.0.0.1:8000/v1/auth/token",
      "http://127.0.0.1:8000/v1/chat/completions",
    ]);
  } finally {
    globalThis.fetch = originalFetch;
    if (originalApiBase === undefined) {
      delete process.env.CORTEX_API_BASE;
    } else {
      process.env.CORTEX_API_BASE = originalApiBase;
    }
  }
});

test("processes the wechat notification queue through the managed bot", async () => {
  const tmpRoot = await fs.mkdtemp(path.join(os.tmpdir(), "wechat-channel-"));
  const queueFile = path.join(tmpRoot, "notify_queue.json");
  const messages: Array<string | { text?: string }> = [];

  await fs.writeFile(
    queueFile,
    JSON.stringify(
      [
        {
          id: "notif_1",
          title: "今晚任务",
          content: "请记得回顾今天的测试结果",
          created_at: Date.now(),
        },
      ],
      null,
      2
    ),
    "utf-8"
  );

  try {
    const runtime = await startWeChatChannel({
      sdk: {
        isLoggedIn() {
          return true;
        },
        async login() {
          throw new Error("login should not be called");
        },
        async start() {
          return new Promise(() => {});
        },
        async createManagedBot() {
          return {
            async sendMessage(message) {
              messages.push(message as string | { text?: string });
            },
          };
        },
      },
      cortexClient: {
        async streamChatCompletion() {
          return { cascadeId: null, content: "ok" };
        },
      },
      notificationQueueFile: queueFile,
      notificationPollIntervalMs: 60_000,
    });

    await runtime.processNotificationQueue();
    runtime.stop();

    const remaining = JSON.parse(await fs.readFile(queueFile, "utf-8"));
    assert.equal(messages.length, 1);
    assert.equal(messages[0], "【今晚任务】\n请记得回顾今天的测试结果");
    assert.deepEqual(remaining, []);
  } finally {
    await fs.rm(tmpRoot, { recursive: true, force: true });
  }
});
