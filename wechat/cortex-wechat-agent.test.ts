import assert from "node:assert/strict";
import * as fs from "node:fs/promises";
import * as os from "node:os";
import * as path from "node:path";
import test from "node:test";

import { CortexWeChatAgent } from "./cortex-wechat-agent.ts";

test("reuses cascade ids per conversation and clears them on reset", async () => {
  const bodies: Array<Record<string, unknown>> = [];
  let callCount = 0;

  const agent = new CortexWeChatAgent({
    cortexClient: {
      async streamChatCompletion(body) {
        bodies.push(body);
        callCount += 1;
        return {
          cascadeId: callCount === 1 ? "cas_1" : "cas_2",
          content: callCount === 1 ? "first" : "second",
        };
      },
    },
  });

  const first = await agent.chat({
    conversationId: "wx-user-1",
    text: "hello",
  });
  const second = await agent.chat({
    conversationId: "wx-user-1",
    text: "again",
  });

  agent.clearSession("wx-user-1");

  const third = await agent.chat({
    conversationId: "wx-user-1",
    text: "fresh",
  });

  assert.equal(first.text, "first");
  assert.equal(second.text, "second");
  assert.equal(third.text, "second");

  assert.equal(bodies.length, 3);
  assert.equal(bodies[0]?.cascade_id, undefined);
  assert.equal(bodies[1]?.cascade_id, "cas_1");
  assert.equal(bodies[2]?.cascade_id, undefined);

  const firstSystem = String(bodies[0]?.system_prompt_append ?? "");
  assert.match(firstSystem, /微信/);
});

test("encodes image attachments as image_url content for cortex", async () => {
  let capturedBody: Record<string, unknown> | null = null;
  const imagePath = path.join(os.tmpdir(), `wechat-agent-${Date.now()}.png`);
  await fs.writeFile(imagePath, Buffer.from("fake-image"));

  try {
    const agent = new CortexWeChatAgent({
      cortexClient: {
        async streamChatCompletion(body) {
          capturedBody = body;
          return { cascadeId: "cas_img", content: "done" };
        },
      },
    });

    await agent.chat({
      conversationId: "wx-user-image",
      text: "看图说话",
      media: {
        type: "image",
        filePath: imagePath,
        mimeType: "image/png",
      },
    });

    const messages = capturedBody?.messages as Array<Record<string, unknown>>;
    const firstMessage = messages[0];
    const content = firstMessage?.content as Array<Record<string, unknown>>;

    assert.equal(firstMessage?.role, "user");
    assert.equal(content[0]?.type, "text");
    assert.equal(content[1]?.type, "image_url");
    assert.match(String((content[1]?.image_url as { url?: string })?.url ?? ""), /^data:image\/png;base64,/);
  } finally {
    await fs.rm(imagePath, { force: true });
  }
});

test("normalizes wildcard image MIME types from weixin-agent-sdk before sending them to cortex", async () => {
  let capturedBody: Record<string, unknown> | null = null;
  const imagePath = path.join(os.tmpdir(), `wechat-agent-wildcard-${Date.now()}.png`);
  await fs.writeFile(imagePath, Buffer.from("fake-image"));

  try {
    const agent = new CortexWeChatAgent({
      cortexClient: {
        async streamChatCompletion(body) {
          capturedBody = body;
          return { cascadeId: "cas_img_wildcard", content: "done" };
        },
      },
    });

    await agent.chat({
      conversationId: "wx-user-image-wildcard",
      text: "看图说话",
      media: {
        type: "image",
        filePath: imagePath,
        mimeType: "image/*",
      },
    });

    const messages = capturedBody?.messages as Array<Record<string, unknown>>;
    const firstMessage = messages[0];
    const content = firstMessage?.content as Array<Record<string, unknown>>;

    assert.equal(firstMessage?.role, "user");
    assert.match(
      String((content[1]?.image_url as { url?: string })?.url ?? ""),
      /^data:image\/png;base64,/
    );
  } finally {
    await fs.rm(imagePath, { force: true });
  }
});

test("wraps non-image attachments as text notes and keeps the last cascade id when updates omit one", async () => {
  const bodies: Array<Record<string, unknown>> = [];
  let callCount = 0;

  const agent = new CortexWeChatAgent({
    cortexClient: {
      async streamChatCompletion(body) {
        bodies.push(body);
        callCount += 1;

        if (callCount === 1) {
          return { cascadeId: "cas_audio", content: "heard" };
        }

        if (callCount === 2) {
          return { cascadeId: null, content: "still heard" };
        }

        return { cascadeId: null, content: "final" };
      },
    },
  });

  await agent.chat({
    conversationId: "wx-user-audio",
    text: "请总结这段语音",
    media: {
      type: "audio",
      filePath: "/tmp/user-voice.wav",
      mimeType: "audio/wav",
      fileName: "user-voice.wav",
    },
  });

  await agent.chat({
    conversationId: "wx-user-audio",
    text: "继续",
  });

  await agent.chat({
    conversationId: "wx-user-audio",
    text: "再继续",
  });

  assert.equal(bodies.length, 3);
  assert.equal(bodies[1]?.cascade_id, "cas_audio");
  assert.equal(bodies[2]?.cascade_id, "cas_audio");

  const firstMessage = (bodies[0]?.messages as Array<Record<string, unknown>>)[0];
  const firstContent = String(firstMessage?.content ?? "");
  assert.match(firstContent, /请总结这段语音/);
  assert.match(firstContent, /\[用户附带了 audio 文件\]/);
  assert.match(firstContent, /文件路径: \/tmp\/user-voice\.wav/);
  assert.match(firstContent, /MIME: audio\/wav/);
  assert.match(firstContent, /文件名: user-voice\.wav/);
});

test("uses the default image prompt and returns a placeholder when cortex sends no text", async () => {
  let capturedBody: Record<string, unknown> | null = null;
  const imagePath = path.join(os.tmpdir(), `wechat-agent-empty-${Date.now()}.png`);
  await fs.writeFile(imagePath, Buffer.from("fake-image"));

  try {
    const agent = new CortexWeChatAgent({
      cortexClient: {
        async streamChatCompletion(body) {
          capturedBody = body;
          return { cascadeId: null, content: "" };
        },
      },
    });

    const response = await agent.chat({
      conversationId: "wx-user-empty-image",
      text: "",
      media: {
        type: "image",
        filePath: imagePath,
        mimeType: "image/png",
      },
    });

    const messages = capturedBody?.messages as Array<Record<string, unknown>>;
    const firstMessage = messages[0];
    const content = firstMessage?.content as Array<Record<string, unknown>>;

    assert.equal(content[0]?.type, "text");
    assert.equal(content[0]?.text, "请分析这张图片");
    assert.equal(response.text, "(没有文本输出)");
  } finally {
    await fs.rm(imagePath, { force: true });
  }
});

test("turns markdown image replies into wechat media responses", async () => {
  const agent = new CortexWeChatAgent({
    cortexClient: {
      async streamChatCompletion() {
        return {
          cascadeId: "cas_media_image",
          content: [
            "这是我画好的示意图。",
            "![流程图](http://127.0.0.1:8000/v1/fs?path=%2Ftmp%2Fwechat-diagram.png)",
          ].join("\n"),
        };
      },
    },
  });

  const response = await agent.chat({
    conversationId: "wx-user-media-image",
    text: "发我一张图",
  });

  assert.equal(response.text, "这是我画好的示意图。");
  assert.deepEqual(response.media, {
    type: "image",
    url: "http://127.0.0.1:8000/v1/fs?path=%2Ftmp%2Fwechat-diagram.png",
    fileName: "wechat-diagram.png",
  });
});

test("turns markdown file replies into wechat file responses", async () => {
  const agent = new CortexWeChatAgent({
    cortexClient: {
      async streamChatCompletion() {
        return {
          cascadeId: "cas_media_file",
          content: [
            "整理好了，你直接收这个文件。",
            "[周报](http://127.0.0.1:8000/v1/fs?path=%2Ftmp%2Fweekly-report.pdf)",
          ].join("\n"),
        };
      },
    },
  });

  const response = await agent.chat({
    conversationId: "wx-user-media-file",
    text: "发我文件",
  });

  assert.equal(response.text, "整理好了，你直接收这个文件。");
  assert.deepEqual(response.media, {
    type: "file",
    url: "http://127.0.0.1:8000/v1/fs?path=%2Ftmp%2Fweekly-report.pdf",
    fileName: "weekly-report.pdf",
  });
});

test("keeps cascade ids isolated between different conversations", async () => {
  const bodies: Array<Record<string, unknown>> = [];
  let callCount = 0;

  const agent = new CortexWeChatAgent({
    cortexClient: {
      async streamChatCompletion(body) {
        bodies.push(body);
        callCount += 1;

        if (callCount === 1) {
          return { cascadeId: "cas_a", content: "a1" };
        }

        if (callCount === 2) {
          return { cascadeId: "cas_b", content: "b1" };
        }

        return { cascadeId: null, content: "a2" };
      },
    },
  });

  await agent.chat({
    conversationId: "wx-user-a",
    text: "A1",
  });

  await agent.chat({
    conversationId: "wx-user-b",
    text: "B1",
  });

  await agent.chat({
    conversationId: "wx-user-a",
    text: "A2",
  });

  assert.equal(bodies.length, 3);
  assert.equal(bodies[0]?.cascade_id, undefined);
  assert.equal(bodies[1]?.cascade_id, undefined);
  assert.equal(bodies[2]?.cascade_id, "cas_a");
});

test("logs inbound text-only requests so we can verify what the bridge received", async () => {
  const logs: string[] = [];

  const agent = new CortexWeChatAgent({
    cortexClient: {
      async streamChatCompletion() {
        return { cascadeId: "cas_log", content: "ok" };
      },
    },
    log(message) {
      logs.push(message);
    },
  });

  await agent.chat({
    conversationId: "wx-user-log-text",
    text: "告诉我明天河南禹州的天气",
  });

  assert.equal(logs.length, 3);
  assert.match(logs[0] ?? "", /\[WeChatChannel\] inbound request/);
  assert.match(logs[0] ?? "", /conversationId=wx-user-log-text/);
  assert.match(logs[0] ?? "", /media=none/);
  assert.match(logs[0] ?? "", /text="告诉我明天河南禹州的天气"/);
  assert.match(logs[1] ?? "", /\[WeChatChannel\] cortex request/);
  assert.match(logs[1] ?? "", /conversationId=wx-user-log-text/);
  assert.match(logs[1] ?? "", /priorCascadeId=-/);
  assert.match(logs[1] ?? "", /messageShape=text/);
  assert.match(logs[2] ?? "", /\[WeChatChannel\] cortex response/);
  assert.match(logs[2] ?? "", /conversationId=wx-user-log-text/);
  assert.match(logs[2] ?? "", /returnedCascadeId=cas_log/);
  assert.match(logs[2] ?? "", /storedCascadeId=cas_log/);
  assert.match(logs[2] ?? "", /text="ok"/);
});

test("logs inbound audio media requests when the bridge received a voice file instead of transcript text", async () => {
  const logs: string[] = [];

  const agent = new CortexWeChatAgent({
    cortexClient: {
      async streamChatCompletion() {
        return { cascadeId: "cas_audio_log", content: "ok" };
      },
    },
    log(message) {
      logs.push(message);
    },
  });

  await agent.chat({
    conversationId: "wx-user-log-audio",
    text: "",
    media: {
      type: "audio",
      filePath: "/tmp/inbound-voice.wav",
      mimeType: "audio/wav",
      fileName: "voice.wav",
    },
  });

  assert.equal(logs.length, 3);
  assert.match(logs[0] ?? "", /\[WeChatChannel\] inbound request/);
  assert.match(logs[0] ?? "", /conversationId=wx-user-log-audio/);
  assert.match(logs[0] ?? "", /media=audio/);
  assert.match(logs[0] ?? "", /mime=audio\/wav/);
  assert.match(logs[0] ?? "", /file=\/tmp\/inbound-voice\.wav/);
  assert.match(logs[0] ?? "", /text=""/);
  assert.match(logs[1] ?? "", /\[WeChatChannel\] cortex request/);
  assert.match(logs[1] ?? "", /conversationId=wx-user-log-audio/);
  assert.match(logs[1] ?? "", /priorCascadeId=-/);
  assert.match(logs[1] ?? "", /messageShape=attachment_audio/);
  assert.match(logs[2] ?? "", /\[WeChatChannel\] cortex response/);
  assert.match(logs[2] ?? "", /conversationId=wx-user-log-audio/);
  assert.match(logs[2] ?? "", /returnedCascadeId=cas_audio_log/);
  assert.match(logs[2] ?? "", /storedCascadeId=cas_audio_log/);
  assert.match(logs[2] ?? "", /text="ok"/);
});

test("handles clear commands locally so voice transcripts can reset the session without calling cortex", async () => {
  const bodies: Array<Record<string, unknown>> = [];
  let callCount = 0;

  const agent = new CortexWeChatAgent({
    cortexClient: {
      async streamChatCompletion(body) {
        bodies.push(body);
        callCount += 1;
        return {
          cascadeId: callCount === 1 ? "cas_cmd" : "cas_after_clear",
          content: callCount === 1 ? "before clear" : "after clear",
        };
      },
    },
  });

  await agent.chat({
    conversationId: "wx-user-clear",
    text: "先聊一句",
  });

  const cleared = await agent.chat({
    conversationId: "wx-user-clear",
    text: "/clear",
  });

  await agent.chat({
    conversationId: "wx-user-clear",
    text: "重新开始",
  });

  assert.equal(cleared.text, "✅ 会话已清除，重新开始对话");
  assert.equal(bodies.length, 2);
  assert.equal(bodies[0]?.cascade_id, undefined);
  assert.equal(bodies[1]?.cascade_id, undefined);
});

test("expires idle sessions before reusing cascade ids so stale context does not grow forever", async () => {
  const bodies: Array<Record<string, unknown>> = [];
  let now = 0;

  const agent = new CortexWeChatAgent({
    cortexClient: {
      async streamChatCompletion(body) {
        bodies.push(body);
        return {
          cascadeId: "cas_ttl",
          content: "ok",
        };
      },
    },
    sessionTtlMs: 1_000,
    now: () => now,
  });

  await agent.chat({
    conversationId: "wx-user-ttl",
    text: "first",
  });

  now = 500;
  await agent.chat({
    conversationId: "wx-user-ttl",
    text: "second",
  });

  now = 2_000;
  await agent.chat({
    conversationId: "wx-user-ttl",
    text: "third",
  });

  assert.equal(bodies.length, 3);
  assert.equal(bodies[0]?.cascade_id, undefined);
  assert.equal(bodies[1]?.cascade_id, "cas_ttl");
  assert.equal(bodies[2]?.cascade_id, undefined);
});

test("handles help commands locally and returns usage guidance without calling cortex", async () => {
  const bodies: Array<Record<string, unknown>> = [];

  const agent = new CortexWeChatAgent({
    cortexClient: {
      async streamChatCompletion(body) {
        bodies.push(body);
        return {
          cascadeId: "cas_help",
          content: "should not be called",
        };
      },
    },
  });

  const response = await agent.chat({
    conversationId: "wx-user-help",
    text: "help",
  });

  assert.equal(bodies.length, 0);
  assert.match(response.text ?? "", /可用命令/);
  assert.match(response.text ?? "", /help \/ 帮助/);
  assert.match(response.text ?? "", /\/clear/);
  assert.match(response.text ?? "", /\/new/);
  assert.match(response.text ?? "", /直接发送文本或语音/);
});
