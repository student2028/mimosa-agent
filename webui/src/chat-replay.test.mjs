import assert from "node:assert/strict";
import test from "node:test";

import {
  buildApiContentForMessage,
  buildReplayRequestForUserMessage,
} from "./chat-replay.mjs";

test("voice messages use audio payload instead of display text for API history", () => {
  const audioContent = [
    {
      type: "audio",
      audio: {
        url: "data:audio/webm;base64,AAA",
        duration: 1.25,
      },
    },
  ];

  const result = buildApiContentForMessage({
    content: "🎤 语音消息 (0:01)",
    isVoice: true,
    audioContent,
  });

  assert.deepEqual(result, audioContent);
});

test("redo preserves persisted voice payload and duration", () => {
  const result = buildReplayRequestForUserMessage({
    content: "🎤 语音消息 (0:02)",
    isVoice: true,
    voiceDurationSecs: 2.5,
    audioContent: [
      {
        type: "audio",
        audio: {
          url: "data:audio/webm;base64,BBB",
          duration: 2.5,
        },
      },
    ],
  });

  assert.equal(result.kind, "voice");
  assert.equal(result.durationSecs, 2.5);
  assert.equal(result.audioContent[0].audio.url, "data:audio/webm;base64,BBB");
});
