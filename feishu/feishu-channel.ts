/**
 * feishu-channel.ts
 *
 * Feishu (Lark) IM Channel for Cortex Agent.
 * Connects Feishu bot messages → Cortex Agent HTTP SSE → real-time status feedback → Feishu replies.
 */

import * as lark from "@larksuiteoapi/node-sdk";
import * as fs from "fs";
import * as path from "path";
import * as dotenv from "dotenv";
import { fetch as undiciFetch, Headers as undiciHeaders, Request as undiciRequest, Response as undiciResponse } from "undici";
import { CortexApiClient } from "../channels/cortex-client.ts";

// Polyfill fetch/Headers/Response for Node 16 (native fetch requires Node 18+)
if (typeof globalThis.fetch === "undefined") {
  (globalThis as any).fetch = undiciFetch;
  (globalThis as any).Headers = undiciHeaders;
  (globalThis as any).Request = undiciRequest;
  (globalThis as any).Response = undiciResponse;
}

// Load environment variables early
dotenv.config();

// ─── Exported Global Client ────────────────────────────────────────────────
export let feishuClient: lark.Client | null = null;

// ─── Types ───────────────────────────────────────────────────────────────────

interface BatchedMessage {
  texts: string[];
  images: Array<{ base64: string; mime: string }>;
  timer: ReturnType<typeof setTimeout>;
  chatId: string;
  chatType: string; // "p2p" or "group"
  senderOpenId: string;
}

interface FeishuSession {
  cascadeId: string | null;
  busy: boolean; // true while a cascade is running
  feishuMessageId: string | null; // the card message ID we update in-place
  selectedModel: string | null; // user-selected model for this session
  lastActivity: number;
  abortRequested: boolean; // true when /stop is issued
  pendingTurns: PendingTurn[];
  queueNoticeSent: boolean;
  interactiveState: InteractiveState | null;
  interactiveNoticeKey: string | null;
}

interface PendingTurn {
  prompt: string;
  images?: Array<{ base64: string; mime: string }>;
  chatId: string;
  chatType: string;
}

interface FeishuNotificationItem {
  id: string;
  title: string;
  content: string;
}

interface InteractiveState {
  mode: "agent_question" | "terminal_input";
  prompt: string;
  options: string[];
  commandId?: string;
}

// ─── Constants & State Persistence ──────────────────────────────────────────────

const BATCH_DEBOUNCE_MS = 3000; // 3 seconds debounce for message batching
const SESSION_TTL_MS = 30 * 60 * 1000; // 30 min session TTL

export interface FeishuChatRecord {
  cascadeId: string;
  title: string;
  createdAt: number;
  chatId?: string;
}

const FEISHU_CHATS_FILE = path.join(process.cwd(), "data", "feishu_chats.json");
const FEISHU_NOTIFY_QUEUE_FILE = path.join(process.cwd(), "data", "notify_queue.json");

function readJsonArrayFile<T>(filePath: string): T[] {
  try {
    if (!fs.existsSync(filePath)) return [];
    const raw = fs.readFileSync(filePath, "utf-8");
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed as T[] : [];
  } catch (e) {
    console.error(`[FeishuChannel] Failed to read JSON array ${filePath}:`, e);
    return [];
  }
}

function writeJsonArrayFile(filePath: string, records: unknown[]): void {
  try {
    if (!fs.existsSync(path.dirname(filePath))) {
      fs.mkdirSync(path.dirname(filePath), { recursive: true });
    }
    fs.writeFileSync(filePath, JSON.stringify(records, null, 2));
  } catch (e) {
    console.error(`[FeishuChannel] Failed to write JSON array ${filePath}:`, e);
  }
}

function saveFeishuChatRecord(record: FeishuChatRecord) {
  try {
    let records = readJsonArrayFile<FeishuChatRecord>(FEISHU_CHATS_FILE);
    records.unshift(record);
    if (records.length > 100) records = records.slice(0, 100); // keep last 100
    writeJsonArrayFile(FEISHU_CHATS_FILE, records);
  } catch (e) {
    console.error(`[FeishuChannel] Failed to save chat record:`, e);
  }
}

// ─── Helper: build interactive card JSON ─────────────────────────────────────

function buildProgressCard(
  title: string,
  statusLines: string[],
  finalAnswer?: string,
  model?: string
): Record<string, any> {
  const elements: any[] = [];

  // Status section
  if (statusLines.length > 0) {
    elements.push({
      tag: "div",
      text: {
        tag: "lark_md",
        content: statusLines.join("\n"),
      },
    });
  }

  // Final answer section
  if (finalAnswer) {
    elements.push({ tag: "hr" });
    elements.push({
      tag: "div",
      text: {
        tag: "lark_md",
        content: finalAnswer,
      },
    });
  }

  if (model) {
    elements.push({
      tag: "note",
      elements: [{ tag: "plain_text", content: `Model: ${model}` }],
    });
  }

  return {
    config: { wide_screen_mode: true },
    header: {
      title: {
        tag: "plain_text",
        content: title,
      },
      template: finalAnswer ? "green" : (title.includes("❌") || title.includes("⛔") ? "red" : "blue"),
    },
    elements,
  };
}

function stripAgentMarkup(text: string): string {
  return text
    .replace(/<(thinking|think|thought)>[\s\S]*?(<\/\1>|$)/gi, "")
    .replace(/<tool_call>[\s\S]*?(<\/tool_call>|$)/gi, "")
    .replace(/<Action>[\s\S]*?(<\/Action>|$)/gi, "")
    .trim();
}

function truncateText(text: string, maxChars: number): string {
  if (text.length <= maxChars) return text;
  return `${text.slice(0, maxChars)}\n...`;
}

function formatToolOutputForCard(toolType: string, content: string): string {
  const clean = truncateText(content.trim(), 1200);
  if (!clean) return "";
  return `**工具输出 ${toolType ? `(${toolType})` : ""}**\n\n\`\`\`\n${clean}\n\`\`\``;
}

function parseInteractivePrompt(content: string): { prompt: string; options: string[] } | null {
  const clean = content.replace(/\r/g, "").trim();
  if (!clean) return null;
  const optionMatches = Array.from(clean.matchAll(/^\s*\[(\d+)\]\s+(.+)$/gm));
  const hasSelectionPrompt = /请选择|choose|select/i.test(clean);
  if (!hasSelectionPrompt && optionMatches.length === 0) return null;
  const options = optionMatches.map((m) => `${m[1]}. ${m[2].trim()}`);
  return {
    prompt: clean,
    options,
  };
}

// ─── Main ────────────────────────────────────────────────────────────────────

export function startFeishuChannel(): void {
  const appId = process.env.FEISHU_APP_ID;
  const appSecret = process.env.FEISHU_APP_SECRET;

  if (!appId || !appSecret) {
    console.warn("[FeishuChannel] FEISHU_APP_ID or FEISHU_APP_SECRET not configured, skipping.");
    return;
  }

  // Lark API client
  const larkClient = new lark.Client({
    appId,
    appSecret,
    appType: lark.AppType.SelfBuild,
    domain: lark.Domain.Feishu,
  });
  
  feishuClient = larkClient;

  // State
  const messageBatch = new Map<string, BatchedMessage>();
  const sessions = new Map<string, FeishuSession>();
  const apiBase = process.env.CORTEX_API_BASE || "http://127.0.0.1:8000";
  const cortexClient = new CortexApiClient({ apiBase });

  async function getAvailableModels(): Promise<string[]> {
    try {
      const resp = await cortexClient.fetchWithAuth(`${apiBase}/v1/models`);
      if (resp.ok) {
        const data = await resp.json() as { data?: Array<{ id?: string }> };
        if (data && Array.isArray(data.data)) {
          return data.data
            .map((m) => m.id)
            .filter((id): id is string => typeof id === "string" && id.length > 0);
        }
      }
    } catch (err) {
      console.error("[FeishuChannel] Failed to fetch models:", err);
    }
    return process.env.DEFAULT_MODEL ? [process.env.DEFAULT_MODEL] : [];
  }

  function createSession(): FeishuSession {
    return {
      cascadeId: null,
      busy: false,
      feishuMessageId: null,
      selectedModel: null,
      lastActivity: Date.now(),
      abortRequested: false,
      pendingTurns: [],
      queueNoticeSent: false,
      interactiveState: null,
      interactiveNoticeKey: null,
    };
  }

  function getOrCreateSession(chatId: string): FeishuSession {
    let session = sessions.get(chatId);
    if (!session || Date.now() - session.lastActivity > SESSION_TTL_MS) {
      session = createSession();
      sessions.set(chatId, session);
    }
    session.lastActivity = Date.now();
    return session;
  }

  // ─── Feishu API helpers ──────────────────────────────────────────────────

  async function sendCardMessage(
    chatId: string,
    chatType: string,
    card: Record<string, any>
  ): Promise<string | null> {
    try {
      const receiveIdType = chatType === "p2p" ? "open_id" : "chat_id";
      const resp = await (larkClient.im.message.create as any)({
        params: { receive_id_type: receiveIdType },
        data: {
          receive_id: chatId,
          msg_type: "interactive",
          content: JSON.stringify(card),
        },
      });
      const msgId = resp?.data?.message_id || null;
      console.log(`[FeishuChannel] Sent card message: ${msgId}`);
      return msgId;
    } catch (err) {
      console.error("[FeishuChannel] Failed to send card message:", err);
      return null;
    }
  }

  async function updateCardMessage(
    messageId: string,
    card: Record<string, any>
  ): Promise<void> {
    try {
      await (larkClient.im.message.patch as any)({
        path: { message_id: messageId },
        data: {
          msg_type: "interactive",
          content: JSON.stringify(card),
        },
      });
    } catch (err) {
      console.error("[FeishuChannel] Failed to update card message:", err);
    }
  }

  async function sendTextMessage(
    chatId: string,
    chatType: string,
    text: string
  ): Promise<string | null> {
    try {
      const receiveIdType = chatType === "p2p" ? "open_id" : "chat_id";
      const resp = await (larkClient.im.message.create as any)({
        params: { receive_id_type: receiveIdType },
        data: {
          receive_id: chatId,
          msg_type: "text",
          content: JSON.stringify({ text }),
        },
      });
      return resp?.data?.message_id || null;
    } catch (err) {
      console.error("[FeishuChannel] Failed to send text message:", err);
      return null;
    }
  }

  // Upload a local image file to Feishu and get image_key
  async function uploadImage(filePath: string): Promise<string | null> {
    try {
      if (!fs.existsSync(filePath)) {
        console.error(`[FeishuChannel] Image file not found: ${filePath}`);
        return null;
      }
      const resp = await (larkClient.im.image.create as any)({
        data: {
          image_type: "message",
          image: fs.createReadStream(filePath),
        },
      });
      const imageKey = resp?.data?.image_key || resp?.image_key || null;
      console.log(`[FeishuChannel] Uploaded image ${path.basename(filePath)} → key=${imageKey}`);
      return imageKey;
    } catch (err) {
      console.error(`[FeishuChannel] Failed to upload image ${filePath}:`, err);
      return null;
    }
  }

  // Send an image message to a chat
  async function sendImageMessage(
    chatId: string,
    chatType: string,
    imageKey: string
  ): Promise<string | null> {
    try {
      const receiveIdType = chatType === "p2p" ? "open_id" : "chat_id";
      const resp = await (larkClient.im.message.create as any)({
        params: { receive_id_type: receiveIdType },
        data: {
          receive_id: chatId,
          msg_type: "image",
          content: JSON.stringify({ image_key: imageKey }),
        },
      });
      return resp?.data?.message_id || null;
    } catch (err) {
      console.error("[FeishuChannel] Failed to send image message:", err);
      return null;
    }
  }

  // Upload a local file to Feishu and get file_key (for non-image files)
  async function uploadFile(filePath: string): Promise<string | null> {
    try {
      if (!fs.existsSync(filePath)) {
        console.error(`[FeishuChannel] File not found: ${filePath}`);
        return null;
      }
      const stat = fs.statSync(filePath);
      // Skip files over 30MB
      if (stat.size > 30 * 1024 * 1024) {
        console.warn(`[FeishuChannel] File too large to upload (${(stat.size / 1024 / 1024).toFixed(1)}MB): ${filePath}`);
        return null;
      }
      const fileName = path.basename(filePath);
      const ext = path.extname(fileName).toLowerCase();
      let fileType = "stream"; // default: generic binary
      if ([".xls", ".xlsx", ".csv"].includes(ext)) fileType = "xls";
      else if ([".ppt", ".pptx"].includes(ext)) fileType = "ppt";
      else if ([".pdf"].includes(ext)) fileType = "pdf";
      else if ([".doc", ".docx"].includes(ext)) fileType = "doc";
      else if ([".mp4", ".mov", ".avi", ".mkv", ".webm"].includes(ext)) fileType = "mp4";

      const resp = await (larkClient.im.file.create as any)({
        data: {
          file_type: fileType,
          file_name: fileName,
          file: fs.createReadStream(filePath),
        },
      });
      const fileKey = resp?.data?.file_key || resp?.file_key || null;
      console.log(`[FeishuChannel] Uploaded file ${fileName} (${fileType}) → key=${fileKey}`);
      return fileKey;
    } catch (err) {
      console.error(`[FeishuChannel] Failed to upload file ${filePath}:`, err);
      return null;
    }
  }

  // Send a file message to a chat
  async function sendFileMessage(
    chatId: string,
    chatType: string,
    fileKey: string
  ): Promise<string | null> {
    try {
      const receiveIdType = chatType === "p2p" ? "open_id" : "chat_id";
      const resp = await (larkClient.im.message.create as any)({
        params: { receive_id_type: receiveIdType },
        data: {
          receive_id: chatId,
          msg_type: "file",
          content: JSON.stringify({ file_key: fileKey }),
        },
      });
      return resp?.data?.message_id || null;
    } catch (err) {
      console.error("[FeishuChannel] Failed to send file message:", err);
      return null;
    }
  }

  // Download a user-sent image from Feishu using messageResource API
  async function downloadFeishuImage(
    messageId: string,
    imageKey: string
  ): Promise<{ base64: string; mime: string } | null> {
    try {
      const resp = await (larkClient.im.messageResource.get as any)({
        params: { type: "image" },
        path: { message_id: messageId, file_key: imageKey },
      });

      // Handle raw stream/buffer extraction natively based on Lark SDK actual output format
      let buffer: Buffer;
      
      if (typeof resp.getReadableStream === 'function') {
        const stream = resp.getReadableStream();
        const chunks: Buffer[] = [];
        for await (const chunk of stream) {
          chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
        }
        buffer = Buffer.concat(chunks);
      } else if (resp.data && Buffer.isBuffer(resp.data)) {
        buffer = resp.data;
      } else if (typeof resp[Symbol.asyncIterator] === 'function') {
        const chunks: Buffer[] = [];
        for await (const chunk of resp) {
          chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
        }
        buffer = Buffer.concat(chunks);
      } else {
        throw new Error('Unsupported response format from Lark SDK');
      }

      const base64 = buffer.toString("base64");
      const contentType = resp.headers?.["content-type"] || "image/png";
      const mime = contentType.split(";")[0].trim();

      console.log(`[FeishuChannel] Downloaded image ${imageKey}: ${buffer.length} bytes, mime=${mime}`);
      return { base64, mime };
    } catch (err) {
      console.error(`[FeishuChannel] Failed to download image ${imageKey}:`, err);
      return null;
    }
  }

  // Download a non-image file
  async function downloadFeishuFile(
    messageId: string,
    fileKey: string
  ): Promise<Buffer | null> {
    try {
      const resp = await (larkClient.im.messageResource.get as any)({
        params: { type: "file" },
        path: { message_id: messageId, file_key: fileKey },
      });

      // Use same logic as image download for extraction
      let buffer: Buffer;
      if (typeof resp.getReadableStream === 'function') {
        const stream = resp.getReadableStream();
        const chunks: Buffer[] = [];
        for await (const chunk of stream) {
          chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
        }
        buffer = Buffer.concat(chunks);
      } else if (resp.data && Buffer.isBuffer(resp.data)) {
        buffer = resp.data;
      } else if (typeof resp[Symbol.asyncIterator] === 'function') {
        const chunks: Buffer[] = [];
        for await (const chunk of resp) {
          chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
        }
        buffer = Buffer.concat(chunks);
      } else {
        throw new Error('Unsupported response format from Lark SDK');
      }
      
      console.log(`[FeishuChannel] Downloaded file ${fileKey}: ${buffer.length} bytes`);
      return buffer;
    } catch (err) {
      console.error(`[FeishuChannel] Failed to download file ${fileKey}:`, err);
      return null;
    }
  }

  // Process and extract local attachments (images/files) generated by the agent
  async function processAndUploadImages(text: string, chatId: string, chatType: string): Promise<{newText: string, imageCount: number, fileCount: number}> {
    const IMAGE_EXTS = new Set([".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".ico"]);
    const SAFE_FILE_EXTS = new Set([
      ...IMAGE_EXTS, ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
      ".txt", ".md", ".csv", ".json", ".mp3", ".mp4", ".wav", ".zip",
    ]);
    const isImageExt = (name: string) => IMAGE_EXTS.has(path.extname(name).toLowerCase());
    const isSafeExt = (name: string) => SAFE_FILE_EXTS.has(path.extname(name).toLowerCase());

    const ALLOWED_ROOTS = [
      path.resolve(process.cwd()),
      path.resolve(process.env.HOME || "/tmp", "Desktop"),
      path.resolve(process.env.HOME || "/tmp", "Downloads"),
      "/tmp",
    ];
    function isAllowedPath(p: string): boolean {
      const resolved = path.resolve(p);
      if (!isSafeExt(resolved)) return false;
      return ALLOWED_ROOTS.some(root => resolved.startsWith(root + path.sep) || resolved === root);
    }

    const norm = (p: string): string => p.replace(/^file:\/\//, "");

    const filePaths = new Set<string>();
    
    const mdImgRegex = /!\[.*?\]\(([^)]+)\)/g;
    const backtickRegex = /`(\/[^`]+\.[a-zA-Z0-9]+)`/g;

    let m;
    while ((m = mdImgRegex.exec(text)) !== null) {
      if (m[1].startsWith("/")) filePaths.add(norm(m[1]));
    }
    while ((m = backtickRegex.exec(text)) !== null) {
      filePaths.add(norm(m[1]));
    }

    let imgSentCount = 0;
    let fileSentCount = 0;
    
    const existingPaths = Array.from(filePaths).filter(p => {
      try { return isAllowedPath(p) && fs.existsSync(p) && fs.statSync(p).isFile(); } catch { return false; }
    });

    for (const fp of existingPaths) {
      if (isImageExt(fp)) {
        const key = await uploadImage(fp);
        if (key && await sendImageMessage(chatId, chatType, key)) imgSentCount++;
      } else {
        const key = await uploadFile(fp);
        if (key && await sendFileMessage(chatId, chatType, key)) fileSentCount++;
      }
    }

    // Clean text optionally (simple replacement for markdown images)
    let cleanText = text;
    for (const fp of existingPaths) {
      if (isImageExt(fp)) {
         cleanText = cleanText.replace(new RegExp(`!\\[[^\\]]*\\]\\(${fp.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\)`, 'g'), '(见图片)');
      }
    }

    return { newText: cleanText, imageCount: imgSentCount, fileCount: fileSentCount };
  }

  // ─── Cascade execution over HTTP SSE ─────────────────────────────────────

  async function runCascadeForChat(
    chatId: string,
    chatType: string,
    prompt: string,
    images?: Array<{ base64: string; mime: string }>
  ): Promise<void> {
    const session = getOrCreateSession(chatId);
    session.interactiveState = null;
    session.interactiveNoticeKey = null;

    // Send initial "thinking" card
    const thinkingCard = buildProgressCard("🤔 正在思考...", ["⏳ 正在处理你的请求..."]);
    const cardMsgId = await sendCardMessage(chatId, chatType, thinkingCard);
    session.feishuMessageId = cardMsgId;

    try {
      session.busy = true;
      session.abortRequested = false;

      const model = session.selectedModel || process.env.DEFAULT_MODEL;
      const feishuPromptContext = [
        "你正在通过飞书(Feishu)与用户对话。",
        "如果需要把图片或文件发回给用户，请直接在最终回复中写出本地绝对路径，桥接层会自动上传并发送附件。",
        "面向飞书用户时，请直接给出结论，不要提到 WebUI、浏览器标签页或前端界面操作。",
      ].join("\n");

      const messages: any[] = [];

      // Format user message
      if (images && images.length > 0) {
        messages.push({
          role: "user",
          content: [
            { type: "text", text: prompt || "请分析这张图片" },
            ...images.map(img => ({ type: "image_url", image_url: { url: `data:${img.mime};base64,${img.base64}` } }))
          ]
        });
      } else {
        messages.push({ role: "user", content: prompt });
      }

      const body: any = {
        messages,
        stream: true,
        system_prompt_append: feishuPromptContext,
      };
      
      if (model) body.model = model;
      if (session.cascadeId) body.cascade_id = session.cascadeId;
      
      let fullContent = "";
      const statusLines: string[] = [];
      let lastCardUpdate = 0;
      let newCascadeId = session.cascadeId;
      let latestToolOutput = "";

      for await (const event of cortexClient.streamChatCompletionEvents(body)) {
        const parsed = event.raw as any;
        const delta = parsed.choices?.[0]?.delta || {};

        if (parsed.cascade_id && !newCascadeId) {
          newCascadeId = parsed.cascade_id;
          session.cascadeId = newCascadeId;
          
          saveFeishuChatRecord({
            cascadeId: newCascadeId,
            title: prompt.length > 40 ? prompt.slice(0, 40) + "..." : prompt,
            createdAt: Date.now(),
            chatId
          });
        }

        if (delta.content) {
          fullContent += delta.content;
        }
        if (delta.replace_content) {
          fullContent = delta.replace_content;
        }
        if (delta.tool_call) {
          const tc = delta.tool_call;
          if (tc.title) {
            const statusStr = tc.status === 1 ? "⏳ 执行" : (tc.status === 3 ? "✅ 完成" : "❌ 失败");
            const line = `${statusStr} ${tc.title}`;
            if (!statusLines.includes(line)) {
                statusLines.push(line);
                while (statusLines.length > 8) statusLines.shift();
            }
          }
          if (typeof tc.content === "string" && tc.content.trim()) {
            latestToolOutput = formatToolOutputForCard(String(tc.toolType || tc.title || ""), tc.content);
            const interactivePrompt = parseInteractivePrompt(tc.content);
            if (interactivePrompt && tc.commandId) {
              session.interactiveState = {
                mode: "terminal_input",
                prompt: interactivePrompt.prompt,
                options: interactivePrompt.options,
                commandId: String(tc.commandId),
              };
              const promptKey = `${tc.commandId}:${interactivePrompt.prompt}`;
              if (session.interactiveNoticeKey !== promptKey) {
                session.interactiveNoticeKey = promptKey;
                void sendTextMessage(
                  chatId,
                  chatType,
                  `⚠️ 当前工具正在等待你的输入，请直接回复选项编号${interactivePrompt.options.length ? `（${interactivePrompt.options.map((_, idx) => idx + 1).join("/")}）` : ""}。`
                );
              }
            } else if (tc.commandId && session.interactiveState?.commandId === tc.commandId) {
              session.interactiveState = null;
              session.interactiveNoticeKey = null;
            }
          }
          if (tc.awaitingAnswer && typeof tc.question === "string" && tc.question.trim()) {
            session.interactiveState = {
              mode: "agent_question",
              prompt: tc.question,
              options: Array.isArray(tc.options) ? tc.options.map((opt: unknown) => String(opt)) : [],
            };
            latestToolOutput = `**需要你的确认**\n\n${tc.question}${
              session.interactiveState.options.length
                ? "\n\n" + session.interactiveState.options.map((opt, idx) => `${idx + 1}. ${opt}`).join("\n")
                : ""
            }\n\n请直接回复你的选择。`;
          }
        }

        // Check if user requested abort
        if (session.abortRequested && newCascadeId) {
          try {
            await cortexClient.fetchWithAuth(`${apiBase}/v1/cascade/${newCascadeId}/cancel`, { method: "POST" });
            console.log(`[FeishuChannel] Cancelled cascade ${newCascadeId} via user request`);
          } catch (e) {
            console.error("[FeishuChannel] Failed to cancel:", e);
          }
          if (cardMsgId) {
            await updateCardMessage(cardMsgId, buildProgressCard("⛔ 已停止", statusLines, "\n🛑 用户手动停止了任务", model));
          }
          session.busy = false;
          session.abortRequested = false;
          return;
        }

        // Throttled UI update (every 1.5s)
        const now = Date.now();
        if (cardMsgId && now - lastCardUpdate > 1500) {
          lastCardUpdate = now;
          let displayContent = stripAgentMarkup(fullContent);
          if (session.interactiveState) {
            const opts = session.interactiveState.options.length
              ? "\n\n" + session.interactiveState.options.map((opt, idx) => `${idx + 1}. ${opt}`).join("\n")
              : "";
            displayContent = `**等待你的回复**\n\n${session.interactiveState.prompt}${opts}\n\n请直接在飞书回复。`;
          } else if (!displayContent && latestToolOutput) {
            displayContent = latestToolOutput;
          } else if (displayContent && latestToolOutput) {
            displayContent = `${displayContent}\n\n${latestToolOutput}`;
          }
          await updateCardMessage(cardMsgId, buildProgressCard("⚙️ 正在执行任务...", statusLines, displayContent || undefined, model));
        }
      }

      // Process images/files from raw text
      let finalCleanText = stripAgentMarkup(fullContent);
      const attached = await processAndUploadImages(finalCleanText, chatId, chatType);
      
      let attachNote = "";
      if (attached.imageCount > 0 || attached.fileCount > 0) {
          const parts = [];
          if (attached.imageCount > 0) parts.push(`📷 ${attached.imageCount} 张图片`);
          if (attached.fileCount > 0) parts.push(`📎 ${attached.fileCount} 个文件`);
          attachNote = `\n\n*(已发送 ${parts.join("、")})*`;
      }

      // Final completion card
      if (cardMsgId) {
        const shortId = newCascadeId ? newCascadeId.slice(0, 8) : "";
        const finalCard = buildProgressCard(
          `✅ 任务完成 (${shortId})`,
          statusLines,
          (attached.newText || "(没有文本输出)") + attachNote,
          model
        );
        await updateCardMessage(cardMsgId, finalCard);
      } else if (attached.newText) {
        await sendTextMessage(chatId, chatType, attached.newText);
      }

    } catch (err) {
      console.error(`[FeishuChannel] Cascade error for chat ${chatId}:`, err);
      if (cardMsgId) {
        const errorCard = buildProgressCard("❌ 出错了", [
          `错误: ${err instanceof Error ? err.message : String(err)}`,
        ]);
        await updateCardMessage(cardMsgId, errorCard);
      }
    } finally {
      session.busy = false;
      session.lastActivity = Date.now();
      if (session.interactiveState?.mode === "terminal_input") {
        session.interactiveState = null;
        session.interactiveNoticeKey = null;
      }

      const nextTurn = session.pendingTurns.shift();
      if (session.pendingTurns.length === 0) {
        session.queueNoticeSent = false;
      }
      if (nextTurn) {
        const remaining = session.pendingTurns.length;
        void sendTextMessage(
          nextTurn.chatId,
          nextTurn.chatType,
          remaining > 0
            ? `📋 开始处理队列中的下一条消息（后面还有 ${remaining} 条）...`
            : "📋 开始处理队列中的下一条消息..."
        );
        queueMicrotask(() => {
          runCascadeForChat(nextTurn.chatId, nextTurn.chatType, nextTurn.prompt, nextTurn.images).catch((queueErr) => {
            console.error("[FeishuChannel] Failed to process queued turn:", queueErr);
          });
        });
      }
    }
  }

  // ─── /model command handler ──────────────────────────────────────────────

  async function handleModelCommand(
    chatId: string,
    chatType: string,
    args: string
  ): Promise<void> {
    const session = getOrCreateSession(chatId);

    const cmd = args.trim().toLowerCase();
    const models = await getAvailableModels();

    if (!cmd || cmd === "help") {
      const current = session.selectedModel || process.env.DEFAULT_MODEL || "(默认)";
      const lines = [
        `📋 **可用模型列表**：`,
        ...models.map((m, i) => `${i + 1}. \`${m}\`${m === session.selectedModel ? " ✅ 当前" : ""}`),
        ``,
        `当前模型: \`${current}\``,
        ``,
        `**用法**:`,
        `/model list — 查看可用模型`,
        `/model 1 — 按序号选择`,
        `/model reset — 恢复默认`,
      ];
      await sendTextMessage(chatId, chatType, lines.join("\n"));
      return;
    }

    if (cmd === "list") {
      const current = session.selectedModel || process.env.DEFAULT_MODEL || "(默认)";
      const lines = models.map((m, i) =>
        `${i + 1}. \`${m}\`${m === session.selectedModel ? " ✅" : ""}`
      );
      lines.push(`\n当前: \`${current}\``);
      await sendTextMessage(chatId, chatType, lines.join("\n"));
      return;
    }

    if (cmd === "reset" || cmd === "default") {
      session.selectedModel = null;
      session.cascadeId = null; 
      const defaultModel = process.env.DEFAULT_MODEL || "(系统默认)";
      await sendTextMessage(chatId, chatType, `✅ 已恢复默认模型: \`${defaultModel}\``);
      return;
    }

    const idx = parseInt(cmd, 10);
    if (!isNaN(idx) && idx >= 1 && idx <= models.length) {
      session.selectedModel = models[idx - 1];
      session.cascadeId = null; 
      await sendTextMessage(chatId, chatType, `✅ 模型已切换为: \`${session.selectedModel}\``);
      return;
    }

    const match = models.find((m) => m.toLowerCase().includes(cmd));
    if (match) {
      session.selectedModel = match;
      session.cascadeId = null;
      await sendTextMessage(chatId, chatType, `✅ 模型已切换为: \`${session.selectedModel}\``);
      return;
    }

    await sendTextMessage(chatId, chatType,
      `❌ 未找到匹配的模型 "${args.trim()}"\n\n发送 /model list 查看可用模型`
    );
  }

  // ─── Message batching ────────────────────────────────────────────────────

  function dispatchTurnForChat(
    chatId: string,
    chatType: string,
    prompt: string,
    images?: Array<{ base64: string; mime: string }>
  ): void {
    const session = getOrCreateSession(chatId);
    if (session.busy) {
      session.pendingTurns.push({ chatId, chatType, prompt, images });
      if (!session.queueNoticeSent) {
        session.queueNoticeSent = true;
        void sendTextMessage(chatId, chatType, "📋 当前任务仍在执行，已将你的新消息加入队列。");
      }
      return;
    }
    runCascadeForChat(chatId, chatType, prompt, images).catch((err) => {
      console.error(`[FeishuChannel] runCascadeForChat failed:`, err);
    });
  }

  function flushBatch(chatId: string): void {
    const batch = messageBatch.get(chatId);
    if (!batch || (batch.texts.length === 0 && batch.images.length === 0)) return;
    messageBatch.delete(chatId);

    const combinedText = batch.texts.join("\n") || (batch.images.length > 0 ? "请分析这张图片" : "");
    const batchImages = batch.images.length > 0 ? batch.images : undefined;
    console.log(
      `[FeishuChannel] Flushing ${batch.texts.length} messages + ${batch.images.length} images for chat ${chatId}`
    );

    dispatchTurnForChat(chatId, batch.chatType, combinedText, batchImages);
  }

  function enqueueMessage(
    chatId: string,
    chatType: string,
    senderOpenId: string,
    text: string,
    images?: Array<{ base64: string; mime: string }>
  ): void {
    let batch = messageBatch.get(chatId);
    if (batch) {
      clearTimeout(batch.timer);
      if (text) batch.texts.push(text);
      if (images) batch.images.push(...images);
    } else {
      batch = {
        texts: text ? [text] : [],
        images: images ? [...images] : [],
        timer: null as any,
        chatId,
        chatType,
        senderOpenId,
      };
      messageBatch.set(chatId, batch);
    }
    batch.timer = setTimeout(() => flushBatch(chatId), BATCH_DEBOUNCE_MS);
  }

  // ─── Event dispatcher (WebSocket) ────────────────────────────────────────

  let processingNotifyQueue = false;

  async function sendTerminalInputToCascade(cascadeId: string, input: string): Promise<boolean> {
    try {
      const resp = await cortexClient.fetchWithAuth(`${apiBase}/v1/cascade/${cascadeId}/terminal-input`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ input, submit: true }),
      });
      return resp.ok;
    } catch (err) {
      console.error("[FeishuChannel] Failed to send terminal input:", err);
      return false;
    }
  }

  async function processNotificationQueue(): Promise<void> {
    if (processingNotifyQueue) return;
    processingNotifyQueue = true;
    try {
      const queue = readJsonArrayFile<FeishuNotificationItem>(FEISHU_NOTIFY_QUEUE_FILE);
      if (queue.length === 0) return;
      const [next, ...rest] = queue;
      const ok = await pushNotificationToFeishu(next.title, next.content);
      if (ok) {
        writeJsonArrayFile(FEISHU_NOTIFY_QUEUE_FILE, rest);
      }
    } catch (err) {
      console.error("[FeishuChannel] Failed to process notification queue:", err);
    } finally {
      processingNotifyQueue = false;
    }
  }

  const eventDispatcher = new lark.EventDispatcher({}).register({
    "im.message.receive_v1": async (data: any) => {
      try {
        const message = data?.message;
        if (!message) return;

        const msgType = message.message_type;
        const chatId = message.chat_id;
        const chatType = message.chat_type; // "p2p" or "group"
        const senderOpenId = data?.sender?.sender_id?.open_id || "";

        const supportedTypes = ["text", "image", "audio", "media", "file"];
        if (!supportedTypes.includes(msgType)) {
          return;
        }

        let text = "";
        let incomingImages: Array<{ base64: string; mime: string }> = [];
        try {
          const content = JSON.parse(message.content || "{}");
          if (msgType === "text") {
            text = (content.text || "").trim();
          } else if (msgType === "image") {
            const imageKey = content.image_key;
            if (imageKey && message.message_id) {
              const downloaded = await downloadFeishuImage(message.message_id, imageKey);
              if (downloaded) incomingImages.push(downloaded);
            }
          } else if (msgType === "audio" || msgType === "media" || msgType === "file") {
            const fileKey = content.file_key;
            if (fileKey && message.message_id) {
              void sendTextMessage(chatType === "p2p" ? senderOpenId : chatId, chatType, `📥 收到 ${msgType} 文件，正在下载到本地...`);
              const fileData = await downloadFeishuFile(message.message_id, fileKey);
              if (fileData) {
                const tmpDir = path.join(process.cwd(), "tmp", `feishu_transfer_${Date.now()}`);
                if (!fs.existsSync(tmpDir)) fs.mkdirSync(tmpDir, { recursive: true });
                
                let ext = ".bin";
                if (content.file_name) ext = path.extname(content.file_name) || ext;
                else if (msgType === "audio") ext = ".ogg";
                else if (msgType === "media") ext = ".mp4";

                const savePath = path.join(tmpDir, `feishu_${Date.now()}${ext}`);
                fs.writeFileSync(savePath, fileData);
                
                void sendTextMessage(chatType === "p2p" ? senderOpenId : chatId, chatType, `✅ 已将文件保存至本地: \`${savePath}\``);
                text = `[User sent a ${msgType} file saved to: ${savePath}]`;
              }
            }
          }
        } catch {
          console.warn("[FeishuChannel] Failed to parse message content");
          return;
        }

        if (chatType === "group") {
          const mentions = data?.message?.mentions || [];
          const botMentioned = mentions.some((m: any) => m.id?.open_id && m.name);
          if (!botMentioned) return;
          for (const m of mentions) {
            text = text.replace(m.key || "", "").trim();
          }
        }

        if (!text && incomingImages.length === 0) return;

        const effectiveChatId = chatType === "p2p" ? senderOpenId : chatId;

        // Command processing
        if (text.startsWith("/status") || text === "当前模型" || text === "输出当前模型") {
          const session = sessions.get(effectiveChatId);
          const model = session?.selectedModel || process.env.DEFAULT_MODEL || "(系统默认)";
          const lines = [
            `📊 **当前会话状态**`,
            `Cascade ID: \`${session?.cascadeId || "(无)"}\``,
            `当前模型: \`${model}\``,
            `API Endpoint: \`${process.env.CORTEX_API_BASE || 'http://127.0.0.1:8000'}\``,
          ];
          await sendTextMessage(effectiveChatId, chatType, lines.join("\n"));
          return;
        }

        if (text === "/stop" || text === "/cancel" || text === "停止会话") {
          const session = sessions.get(effectiveChatId);
          messageBatch.delete(effectiveChatId);
          if (session) {
            session.pendingTurns = [];
            session.queueNoticeSent = false;
            session.interactiveState = null;
            session.interactiveNoticeKey = null;
          }
          if (!session || !session.busy || !session.cascadeId) {
            await sendTextMessage(effectiveChatId, chatType, "ℹ️ 当前没有正在运行的任务。");
            return;
          }
          session.abortRequested = true;
          await sendTextMessage(effectiveChatId, chatType, "⏳ 正在停止当前任务，并清空等待队列...");
          return;
        }

        if (text === "/new" || text === "新会话") {
          const session = sessions.get(effectiveChatId);
          messageBatch.delete(effectiveChatId);
          if (session) {
            if (session.busy) {
              session.pendingTurns = [];
              session.queueNoticeSent = false;
              await sendTextMessage(effectiveChatId, chatType, "⏳ 当前任务仍在运行，请先发送 /stop 停止后再开启新会话。");
              return;
            }
            session.cascadeId = null;
            session.busy = false;
            session.abortRequested = false;
            session.pendingTurns = [];
            session.queueNoticeSent = false;
            session.interactiveState = null;
            session.interactiveNoticeKey = null;
          }
          await sendTextMessage(effectiveChatId, chatType, "🆕 已开启新对话，之前的上下文已清除。");
          return;
        }

        if (text.startsWith("/model")) {
          await handleModelCommand(effectiveChatId, chatType, text.slice("/model".length).trim());
          return;
        }
        if (text === "模型列表") {
          await handleModelCommand(effectiveChatId, chatType, "list");
          return;
        }
        if (text === "模型") {
          await handleModelCommand(effectiveChatId, chatType, "");
          return;
        }

        const session = sessions.get(effectiveChatId);
        if (text && session?.busy && session.cascadeId && session.interactiveState?.mode === "terminal_input") {
          const ok = await sendTerminalInputToCascade(session.cascadeId, text.trim());
          if (ok) {
            await sendTextMessage(effectiveChatId, chatType, `✅ 已将你的选择发送给当前任务：\`${text.trim()}\``);
            session.interactiveState = null;
            session.interactiveNoticeKey = null;
          } else {
            await sendTextMessage(effectiveChatId, chatType, "❌ 当前无法把输入发送到运行中的任务，请稍后重试或发送 /stop。");
          }
          return;
        }

        enqueueMessage(effectiveChatId, chatType, senderOpenId, text, incomingImages.length > 0 ? incomingImages : undefined);
      } catch (err) {
        console.error("[FeishuChannel] Error handling message event:", err);
      }
    },
  });

  // ─── Start WebSocket client ──────────────────────────────────────────────

  const wsClient = new lark.WSClient({
    appId: appId as string,
    appSecret: appSecret as string,
    domain: lark.Domain.Feishu,
    loggerLevel: lark.LoggerLevel.info,
  });

  wsClient.start({ eventDispatcher });
  console.log("[FeishuChannel] ✅ Cortex Agent Feishu Bridge started via HTTP SSE!");
  console.log(`[FeishuChannel] 📡 Connects to: ${apiBase}`);
  void processNotificationQueue();
  setInterval(() => {
    void processNotificationQueue();
  }, 3000);

  // Session cleanup
  setInterval(() => {
    const now = Date.now();
    for (const [chatId, session] of sessions) {
      if (now - session.lastActivity > SESSION_TTL_MS) {
        sessions.delete(chatId);
      }
    }
  }, 10 * 60 * 1000);
}

// ─── Export API for Proactive Notification ───────────────────────────────────

export async function pushNotificationToFeishu(title: string, markdownContent: string) {
  if (!feishuClient) return false;

  let targetChatId = "";
  if (fs.existsSync(FEISHU_CHATS_FILE)) {
    const records = JSON.parse(fs.readFileSync(FEISHU_CHATS_FILE, "utf-8")) as FeishuChatRecord[];
    for (const r of records) {
      if (r.chatId) {
        targetChatId = r.chatId;
        break;
      }
    }
  }

  if (!targetChatId) return false;

  const card = {
    config: { wide_screen_mode: true },
    header: {
      title: { tag: "plain_text", content: title },
      template: "blue",
    },
    elements: [{ tag: "markdown", content: markdownContent }],
  };

  try {
    const receiveIdType = targetChatId.startsWith('ou_') ? 'open_id' : 'chat_id';
    await (feishuClient.im.message.create as any)({
      params: { receive_id_type: receiveIdType },
      data: {
        receive_id: targetChatId,
        msg_type: "interactive",
        content: JSON.stringify(card),
      }
    });
    return true;
  } catch (e: any) {
    console.error(`[FeishuChannel] Failed to push notification: ${e.message}`);
    return false;
  }
}
