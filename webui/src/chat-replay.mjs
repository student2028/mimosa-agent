function normalizeAudioPart(part) {
  if (!part || typeof part !== "object") return null;
  if (part.type !== "audio") return null;
  const audio = part.audio && typeof part.audio === "object" ? part.audio : {};
  const url = typeof audio.url === "string" ? audio.url : "";
  if (!url.startsWith("data:")) return null;
  return {
    type: "audio",
    audio: {
      url,
      duration: Number.isFinite(audio.duration) ? audio.duration : 0,
    },
  };
}

export function normalizeVoiceAudioContent(rawContent) {
  return Array.isArray(rawContent)
    ? rawContent.map(normalizeAudioPart).filter(Boolean)
    : [];
}

export function isVoiceMessage(message) {
  if (!message || typeof message !== "object") return false;
  const voiceAudio = normalizeVoiceAudioContent(
    message._audioContent ?? message.audioContent,
  );
  return Boolean(message._isVoice || message.isVoice) && voiceAudio.length > 0;
}

export function getVoiceDurationSeconds(message) {
  if (!message || typeof message !== "object") return 0;
  if (Number.isFinite(message._voiceDuration) && message._voiceDuration > 0) {
    return message._voiceDuration;
  }
  if (
    Number.isFinite(message.voiceDurationSecs) &&
    message.voiceDurationSecs > 0
  ) {
    return message.voiceDurationSecs;
  }
  const voiceAudio = normalizeVoiceAudioContent(
    message._audioContent ?? message.audioContent,
  );
  const duration = voiceAudio[0]?.audio?.duration;
  return Number.isFinite(duration) ? duration : 0;
}

export function buildApiContentForMessage(message, fallbackContent = null) {
  if (isVoiceMessage(message)) {
    return normalizeVoiceAudioContent(message._audioContent ?? message.audioContent);
  }
  if (fallbackContent !== null && fallbackContent !== undefined) {
    return fallbackContent;
  }
  return typeof message?.content === "string" ? message.content : "";
}

export function buildReplayRequestForUserMessage(message) {
  if (isVoiceMessage(message)) {
    return {
      kind: "voice",
      audioContent: normalizeVoiceAudioContent(
        message._audioContent ?? message.audioContent,
      ),
      durationSecs: getVoiceDurationSeconds(message),
    };
  }

  return {
    kind: "text",
    promptText: typeof message?.content === "string" ? message.content : "",
    attachments: Array.isArray(message?.attachments) ? message.attachments : [],
  };
}
