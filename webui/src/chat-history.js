/**
 * Chat history data normalization utilities.
 *
 * Pure functions for sanitizing chat data from localStorage.
 * UI rendering remains in app.js.
 *
 * @module chat-history
 */

/**
 * Generate a unique chat ID.
 * @returns {string}
 */
export function generateChatId() {
  return `chat-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

/**
 * Normalize a stored attachment object.
 * @param {Object|null} item
 * @returns {Object|null}
 */
export function normalizeStoredAttachment(item) {
  if (typeof item === "string" && item.startsWith("data:")) {
    return {
      name: "image",
      type: "image/*",
      isImage: true,
      data: item,
      size: 0,
    };
  }
  if (!item || typeof item !== "object") return null;
  return {
    name: typeof item.name === "string" ? item.name : "",
    type: typeof item.type === "string" ? item.type : "",
    isImage: Boolean(item.isImage),
    data: typeof item.data === "string" ? item.data : "",
    size: Number.isFinite(item.size) ? item.size : 0,
  };
}

function normalizeStoredAudioPart(item) {
  if (!item || typeof item !== "object") return null;
  if (item.type !== "audio") return null;
  const audio = item.audio && typeof item.audio === "object" ? item.audio : {};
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

/**
 * Normalize a stored message object.
 * @param {Object|null} item
 * @returns {Object|null}
 */
export function normalizeStoredMessage(item) {
  if (!item || typeof item !== "object") return null;
  const role = typeof item.role === "string" ? item.role : "assistant";
  const content = typeof item.content === "string" ? item.content : "";
  const attachments = Array.isArray(item.attachments)
    ? item.attachments.map(normalizeStoredAttachment).filter(Boolean)
    : [];
  const audioContent = Array.isArray(item.audioContent ?? item._audioContent)
    ? (item.audioContent ?? item._audioContent).map(normalizeStoredAudioPart).filter(Boolean)
    : [];
  const thoughts = Array.isArray(item.thoughts)
    ? item.thoughts.filter((thought) => typeof thought === "string")
    : [];
  const steps = Array.isArray(item.steps)
    ? item.steps.filter((step) => step && typeof step === "object").map((step) => ({ ...step }))
    : [];
  const pendingOptions = Array.isArray(item.pendingOptions)
    ? item.pendingOptions.filter((opt) => typeof opt === "string")
    : [];
  const timestamp = Number.isFinite(item.timestamp) ? item.timestamp : Date.now();
  return {
    role,
    content,
    attachments,
    isVoice: Boolean(item.isVoice || item._isVoice) && audioContent.length > 0,
    audioContent,
    voiceDurationSecs: Number.isFinite(item.voiceDurationSecs)
      ? item.voiceDurationSecs
      : (Number.isFinite(item._voiceDuration) ? item._voiceDuration : 0),
    thoughts,
    steps,
    pendingQuestion: typeof item.pendingQuestion === "string" ? item.pendingQuestion : null,
    pendingOptions,
    timestamp,
  };
}

/**
 * Normalize a stored chat object.
 * @param {Object|null} item
 * @returns {Object|null}
 */
export function normalizeStoredChat(item) {
  if (!item || typeof item !== "object") return null;
  const messages = Array.isArray(item.messages)
    ? item.messages.map(normalizeStoredMessage).filter(Boolean)
    : [];
  return {
    id: typeof item.id === "string" && item.id ? item.id : generateChatId(),
    title: typeof item.title === "string" && item.title.trim() ? item.title : "New chat",
    messages,
    cascadeId: typeof item.cascadeId === "string" && item.cascadeId ? item.cascadeId : (item.cascade_id || null),
    agentId: typeof item.agentId === "string" ? item.agentId : (item.agent_id || ""),
    createdAt: Number.isFinite(item.createdAt) ? item.createdAt : (item.created_at || Date.now()),
    updatedAt: Number.isFinite(item.updatedAt) ? item.updatedAt : (item.updated_at || Date.now()),
  };
}

function stepStatusToUiStatus(status) {
  if (status === "done") return 3;
  if (status === "error") return 5;
  if (status === "canceled") return 6;
  if (status === "waiting") return 9;
  if (status === "running") return 1;
  return 1;
}

function stringifyStepArguments(args) {
  if (!args) return "";
  if (typeof args === "string") return args;
  try {
    return JSON.stringify(args, null, 2);
  } catch {
    return String(args);
  }
}

export function buildMessagesFromTrajectoryPayload(payload, fallbackUserText = "") {
  const serverMessages = Array.isArray(payload?.messages)
    ? payload.messages.map(normalizeStoredMessage).filter(Boolean)
    : [];
  if (serverMessages.length > 0) {
    return serverMessages;
  }

  const steps = Array.isArray(payload?.steps) ? payload.steps : [];
  const messages = [];
  let currentAssistantMessage = null;

  const ensureAssistantMessage = () => {
    if (!currentAssistantMessage) {
      currentAssistantMessage = normalizeStoredMessage({
        role: "assistant",
        content: "",
        thoughts: [],
        steps: [],
      });
      messages.push(currentAssistantMessage);
    }
    return currentAssistantMessage;
  };

  for (let i = 0; i < steps.length; i++) {
    const step = steps[i] || {};
    const stepType = step.step_type || "";
    const assistantPayload = step.assistant_message || {};
    const toolCall = step.tool_call || null;
    const toolName = toolCall?.function?.name || stepType;
    const isFinalTool = toolName === "finish" || toolName === "inform";
    const reasoning = typeof assistantPayload.reasoning_content === "string"
      ? assistantPayload.reasoning_content.trim()
      : "";

    if (stepType === "user_input") {
      const userText = typeof step.output === "string" && step.output.trim()
        ? step.output
        : fallbackUserText;
      const rawImages = Array.isArray(step.metadata?.images) ? step.metadata.images : [];
      const attachments = rawImages
        .map((img) => {
          const mime = typeof img?.mime === "string" ? img.mime : "image/png";
          const base64 = typeof img?.base64 === "string" ? img.base64 : "";
          return base64 ? `data:${mime};base64,${base64}` : null;
        })
        .filter(Boolean)
        .map(normalizeStoredAttachment)
        .filter(Boolean);
      messages.push(normalizeStoredMessage({
        role: "user",
        content: userText,
        attachments,
        timestamp: Number.isFinite(step.completed_at) ? Math.round(step.completed_at * 1000) : Date.now(),
      }));
      currentAssistantMessage = null;
      continue;
    }

    if (reasoning) {
      const assistantMessage = ensureAssistantMessage();
      if (!assistantMessage.thoughts.includes(reasoning)) {
        assistantMessage.thoughts.push(reasoning);
      }
    }

    if (toolCall) {
      const assistantMessage = ensureAssistantMessage();
      assistantMessage.steps.push({
        kind: "tool",
        stepIndex: typeof step.step_number === "number" ? step.step_number : i + 1,
        status: stepStatusToUiStatus(step.status),
        toolType: toolName,
        arguments: stringifyStepArguments(step.arguments),
        content: typeof step.output === "string" && step.output
          ? step.output
          : (typeof step.error === "string" ? step.error : (step.tool_message?.content || "")),
        description: typeof step.error === "string" ? step.error : "",
        awaitingAnswer: Boolean(step.metadata?.awaiting_answer),
        question: typeof step.metadata?.question === "string" ? step.metadata.question : null,
        options: Array.isArray(step.metadata?.options) ? step.metadata.options : [],
      });
      if (step.metadata?.awaiting_answer && typeof step.metadata?.question === "string") {
        assistantMessage.pendingQuestion = step.metadata.question;
        assistantMessage.pendingOptions = Array.isArray(step.metadata?.options)
          ? step.metadata.options.filter((opt) => typeof opt === "string")
          : [];
      }
      if (isFinalTool && typeof step.output === "string" && step.output.trim()) {
        assistantMessage.content = step.output;
      }
    }

    const assistantText = (() => {
      if (stepType === "inform" && typeof step.output === "string" && step.output.trim()) {
        return step.output;
      }
      if (isFinalTool && typeof step.output === "string" && step.output.trim()) {
        return step.output;
      }
      if (typeof assistantPayload.content === "string" && assistantPayload.content.trim()) {
        return assistantPayload.content;
      }
      if (stepType === "error_message" && typeof step.error === "string" && step.error.trim()) {
        return `Error: ${step.error}`;
      }
      return "";
    })();

    if (assistantText) {
      const assistantMessage = ensureAssistantMessage();
      assistantMessage.content = assistantText;
    }
  }

  return messages.map(normalizeStoredMessage).filter(Boolean);
}

function _messageScore(message) {
  const normalized = normalizeStoredMessage(message);
  if (!normalized) return 0;
  return (
    (normalized.content || "").length +
    normalized.thoughts.join("").length * 2 +
    normalized.steps.length * 200 +
    normalized.attachments.length * 100 +
    (normalized.pendingQuestion ? 150 : 0) +
    normalized.pendingOptions.length * 25
  );
}

export function shouldPreferRecoveredMessages(existingMessages, recoveredMessages) {
  const current = Array.isArray(existingMessages)
    ? existingMessages.map(normalizeStoredMessage).filter(Boolean)
    : [];
  const recovered = Array.isArray(recoveredMessages)
    ? recoveredMessages.map(normalizeStoredMessage).filter(Boolean)
    : [];

  if (recovered.length === 0) {
    return false;
  }
  if (current.length === 0) {
    return true;
  }
  if (recovered.length > current.length) {
    return true;
  }

  const currentRoles = current.map((msg) => msg.role).join("|");
  const recoveredRoles = recovered.map((msg) => msg.role).join("|");
  const currentScore = current.reduce((sum, msg) => sum + _messageScore(msg), 0);
  const recoveredScore = recovered.reduce((sum, msg) => sum + _messageScore(msg), 0);

  if (recoveredRoles !== currentRoles && recoveredScore >= currentScore) {
    return true;
  }

  return recoveredScore > currentScore;
}

export function findNearestUserMessageIndex(messages, startExclusiveIndex) {
  if (!Array.isArray(messages) || !Number.isInteger(startExclusiveIndex)) {
    return -1;
  }

  for (let index = startExclusiveIndex - 1; index >= 0; index--) {
    const message = normalizeStoredMessage(messages[index]);
    if (!message) continue;
    if (message.role !== "user") continue;
    const hasContent = typeof message.content === "string" && message.content.length > 0;
    const hasAttachments = Array.isArray(message.attachments) && message.attachments.length > 0;
    if (hasContent || hasAttachments) {
      return index;
    }
  }

  return -1;
}
