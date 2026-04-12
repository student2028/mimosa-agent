import * as fs from "node:fs/promises";
import * as path from "node:path";

type ChatRequest = {
  conversationId: string;
  text: string;
  media?: {
    type: "image" | "audio" | "video" | "file";
    filePath: string;
    mimeType: string;
    fileName?: string;
  };
};

type ChatResponse = {
  text?: string;
  media?: {
    type: "image" | "video" | "file";
    url: string;
    fileName?: string;
  };
};

type CortexStreamResult = {
  cascadeId: string | null;
  content: string;
};

type CortexClientLike = {
  streamChatCompletion(
    body: Record<string, unknown>
  ): Promise<CortexStreamResult>;
};

type WeChatSessionState = {
  cascadeId: string;
  lastActivityAt: number;
};

type ReplyMedia = NonNullable<ChatResponse["media"]>;

export interface CortexWeChatAgentOptions {
  cortexClient: CortexClientLike;
  log?: (message: string) => void;
  sessionTtlMs?: number;
  now?: () => number;
}

export class CortexWeChatAgent {
  private readonly cortexClient: CortexClientLike;
  private readonly log: (message: string) => void;
  private readonly sessionTtlMs: number;
  private readonly now: () => number;
  private readonly sessions = new Map<string, WeChatSessionState>();

  constructor(options: CortexWeChatAgentOptions) {
    this.cortexClient = options.cortexClient;
    this.log = options.log ?? (() => {});
    this.sessionTtlMs = this.resolveSessionTtlMs(options.sessionTtlMs);
    this.now = options.now ?? Date.now;
  }

  async chat(request: ChatRequest): Promise<ChatResponse> {
    this.logInboundRequest(request);

    const localResponse = this.handleLocalCommand(request);
    if (localResponse) {
      return localResponse;
    }

    const existingSession = this.getActiveSession(request.conversationId);
    const messages = await this.buildMessages(request);

    const body: Record<string, unknown> = {
      messages,
      stream: true,
      system_prompt_append: [
        "你正在通过微信(WeChat)与用户对话。",
        "面向微信用户时，请直接给出结论，不要提到 WebUI、浏览器标签页或前端界面操作。",
        "如果用户发来的是图片，请结合图片和文字一起回答。",
      ].join("\n"),
    };

    if (existingSession?.cascadeId) {
      body.cascade_id = existingSession.cascadeId;
    }

    this.logCortexRequest(request, existingSession?.cascadeId ?? null);
    const result = await this.cortexClient.streamChatCompletion(body);
    const activityAt = this.now();
    let storedCascadeId: string | null = null;
    if (result.cascadeId) {
      this.sessions.set(request.conversationId, {
        cascadeId: result.cascadeId,
        lastActivityAt: activityAt,
      });
      storedCascadeId = result.cascadeId;
    } else if (existingSession) {
      this.sessions.set(request.conversationId, {
        cascadeId: existingSession.cascadeId,
        lastActivityAt: activityAt,
      });
      storedCascadeId = existingSession.cascadeId;
    }

    const response = this.buildChatResponse(result.content);
    this.logCortexResponse(request, result, storedCascadeId, response.media?.type);
    return response;
  }

  clearSession(conversationId: string): void {
    this.sessions.delete(conversationId);
  }

  private logInboundRequest(request: ChatRequest): void {
    const normalizedText = JSON.stringify(this.summarizeText(request.text));
    const mediaType = request.media?.type ?? "none";
    const mediaMime = request.media?.mimeType ?? "-";
    const mediaFilePath = request.media?.filePath ?? "-";

    this.log(
      [
        "[WeChatChannel] inbound request",
        `conversationId=${request.conversationId}`,
        `text=${normalizedText}`,
        `media=${mediaType}`,
        `mime=${mediaMime}`,
        `file=${mediaFilePath}`,
      ].join(" ")
    );
  }

  private summarizeText(text: string): string {
    const singleLine = text.replace(/\s+/g, " ").trim();
    if (singleLine.length <= 120) {
      return singleLine;
    }

    return `${singleLine.slice(0, 117)}...`;
  }

  private logCortexRequest(
    request: ChatRequest,
    priorCascadeId: string | null
  ): void {
    const messageShape =
      request.media?.type === "image"
        ? "multimodal_image"
        : request.media
          ? `attachment_${request.media.type}`
          : "text";

    this.log(
      [
        "[WeChatChannel] cortex request",
        `conversationId=${request.conversationId}`,
        `priorCascadeId=${priorCascadeId ?? "-"}`,
        `messageShape=${messageShape}`,
      ].join(" ")
    );
  }

  private logCortexResponse(
    request: ChatRequest,
    result: CortexStreamResult,
    storedCascadeId: string | null,
    mediaType?: ReplyMedia["type"]
  ): void {
    this.log(
      [
        "[WeChatChannel] cortex response",
        `conversationId=${request.conversationId}`,
        `returnedCascadeId=${result.cascadeId ?? "-"}`,
        `storedCascadeId=${storedCascadeId ?? "-"}`,
        `replyMedia=${mediaType ?? "none"}`,
        `text=${JSON.stringify(this.summarizeText(result.content || "(没有文本输出)"))}`,
      ].join(" ")
    );
  }

  private resolveSessionTtlMs(explicitTtlMs?: number): number {
    if (typeof explicitTtlMs === "number" && Number.isFinite(explicitTtlMs)) {
      return Math.max(0, explicitTtlMs);
    }

    const envValue = Number(process.env.WECHAT_SESSION_TTL_MS ?? "");
    if (Number.isFinite(envValue) && envValue >= 0) {
      return envValue;
    }

    return 30 * 60 * 1000;
  }

  private getActiveSession(conversationId: string): WeChatSessionState | null {
    const existingSession = this.sessions.get(conversationId);
    if (!existingSession) {
      return null;
    }

    if (this.sessionTtlMs <= 0) {
      return existingSession;
    }

    const idleMs = this.now() - existingSession.lastActivityAt;
    if (idleMs < this.sessionTtlMs) {
      return existingSession;
    }

    this.sessions.delete(conversationId);
    this.log(
      `[WeChatChannel] session expired conversationId=${conversationId} idleMs=${idleMs} ttlMs=${this.sessionTtlMs}`
    );
    return null;
  }

  private handleLocalCommand(request: ChatRequest): ChatResponse | null {
    const normalized = request.text.trim().toLowerCase();
    if (!normalized) {
      return null;
    }

    if (
      normalized === "help" ||
      normalized === "/help" ||
      normalized === "帮助" ||
      normalized === "命令" ||
      normalized === "?" ||
      normalized === "？"
    ) {
      return {
        text: [
          "可用命令：",
          "1. `help / 帮助`：查看这份说明",
          "2. `/clear`：清除当前会话上下文",
          "3. `/new`：开始一个新会话",
          "4. `/reset`：重置当前会话",
          "",
          "直接发送文本或语音也可以，我会按当前会话继续回答。",
        ].join("\n"),
      };
    }

    if (
      normalized === "/clear" ||
      normalized === "/new" ||
      normalized === "/reset" ||
      normalized === "清除会话" ||
      normalized === "重置会话" ||
      normalized === "新建会话" ||
      normalized === "开始新对话"
    ) {
      this.clearSession(request.conversationId);
      this.log(`[WeChatChannel] session cleared conversationId=${request.conversationId} by command=${normalized}`);
      return { text: "✅ 会话已清除，重新开始对话" };
    }

    return null;
  }

  private async buildMessages(request: ChatRequest): Promise<Array<Record<string, unknown>>> {
    if (request.media?.type === "image") {
      const bytes = await fs.readFile(request.media.filePath);
      const imageMimeType = this.normalizeImageMimeType(
        request.media.filePath,
        request.media.mimeType
      );
      const dataUrl = `data:${imageMimeType};base64,${bytes.toString("base64")}`;
      return [
        {
          role: "user",
          content: [
            { type: "text", text: request.text || "请分析这张图片" },
            { type: "image_url", image_url: { url: dataUrl } },
          ],
        },
      ];
    }

    if (request.media) {
      const attachmentNote = [
        request.text,
        "",
        `[用户附带了 ${request.media.type} 文件]`,
        `文件路径: ${request.media.filePath}`,
        `MIME: ${request.media.mimeType}`,
        request.media.fileName ? `文件名: ${request.media.fileName}` : "",
      ]
        .filter(Boolean)
        .join("\n");

      return [{ role: "user", content: attachmentNote }];
    }

    return [{ role: "user", content: request.text }];
  }

  private normalizeImageMimeType(filePath: string, mimeType: string): string {
    const normalizedMimeType = mimeType.trim().toLowerCase();
    if (
      normalizedMimeType &&
      normalizedMimeType.startsWith("image/") &&
      !normalizedMimeType.includes("*")
    ) {
      return normalizedMimeType;
    }

    const extension = path.extname(filePath).toLowerCase();
    switch (extension) {
      case ".jpg":
      case ".jpeg":
        return "image/jpeg";
      case ".gif":
        return "image/gif";
      case ".webp":
        return "image/webp";
      case ".bmp":
        return "image/bmp";
      case ".heic":
        return "image/heic";
      case ".heif":
        return "image/heif";
      case ".png":
      default:
        return "image/png";
    }
  }

  private buildChatResponse(content: string): ChatResponse {
    const extracted = this.extractReplyMedia(content);
    const response: ChatResponse = {};

    if (extracted.text) {
      response.text = extracted.text;
    }

    if (extracted.media) {
      response.media = extracted.media;
    }

    if (!response.text && !response.media) {
      response.text = "(没有文本输出)";
    }

    return response;
  }

  private extractReplyMedia(content: string): {
    text: string;
    media?: ReplyMedia;
  } {
    const imageMatch = /!\[[^\]]*]\(([^)\s]+(?:\?[^)]*)?)\)/.exec(content);
    if (imageMatch) {
      const extracted = this.buildReplyWithMedia(
        content,
        imageMatch[0],
        imageMatch[1],
        "image"
      );
      if (extracted) {
        return extracted;
      }
    }

    const markdownLinkMatch = /\[[^\]]+]\(([^)\s]+(?:\?[^)]*)?)\)/.exec(content);
    if (markdownLinkMatch) {
      const extracted = this.buildReplyWithMedia(
        content,
        markdownLinkMatch[0],
        markdownLinkMatch[1]
      );
      if (extracted) {
        return extracted;
      }
    }

    const backtickPathMatch = /`(\/[^`\s]+\.[a-zA-Z0-9]+)`/.exec(content);
    if (backtickPathMatch) {
      const extracted = this.buildReplyWithMedia(
        content,
        backtickPathMatch[0],
        backtickPathMatch[1]
      );
      if (extracted) {
        return extracted;
      }
    }

    return { text: content.trim() };
  }

  private buildReplyWithMedia(
    content: string,
    matchedToken: string,
    rawUrl: string,
    forcedType?: ReplyMedia["type"]
  ): { text: string; media?: ReplyMedia } | null {
    const media = this.resolveReplyMedia(rawUrl, forcedType);
    if (!media) {
      return null;
    }

    return {
      text: this.cleanReplyText(content, matchedToken),
      media,
    };
  }

  private resolveReplyMedia(
    rawUrl: string,
    forcedType?: ReplyMedia["type"]
  ): ReplyMedia | null {
    const url = rawUrl.trim();
    if (!url) {
      return null;
    }

    const mediaType = this.inferReplyMediaType(url, forcedType);
    if (!mediaType) {
      return null;
    }

    if (!this.isSupportedReplyMediaUrl(url, mediaType)) {
      return null;
    }

    const fileName = this.deriveReplyMediaFileName(url);
    return {
      type: mediaType,
      url,
      ...(fileName ? { fileName } : {}),
    };
  }

  private inferReplyMediaType(
    rawUrl: string,
    forcedType?: ReplyMedia["type"]
  ): ReplyMedia["type"] | null {
    if (forcedType) {
      return forcedType;
    }

    const fileName = this.deriveReplyMediaFileName(rawUrl);
    const extension = path.extname(fileName ?? "").toLowerCase();
    if (!extension) {
      return this.isFsProxyUrl(rawUrl) ? "file" : null;
    }

    const imageExtensions = new Set([
      ".png",
      ".jpg",
      ".jpeg",
      ".gif",
      ".webp",
      ".bmp",
      ".tiff",
      ".svg",
      ".heic",
      ".heif",
    ]);

    const fileExtensions = new Set([
      ...imageExtensions,
      ".pdf",
      ".doc",
      ".docx",
      ".xls",
      ".xlsx",
      ".ppt",
      ".pptx",
      ".txt",
      ".md",
      ".csv",
      ".json",
      ".zip",
      ".mp3",
      ".mp4",
      ".wav",
    ]);

    if (imageExtensions.has(extension)) {
      return "image";
    }

    if (fileExtensions.has(extension)) {
      return "file";
    }

    return null;
  }

  private isSupportedReplyMediaUrl(
    rawUrl: string,
    mediaType: ReplyMedia["type"]
  ): boolean {
    if (rawUrl.startsWith("/")) {
      return true;
    }

    try {
      const parsed = new URL(rawUrl);
      if (!/^https?:$/.test(parsed.protocol)) {
        return false;
      }

      if (mediaType === "image") {
        return true;
      }

      return this.isFsProxyUrl(rawUrl) || Boolean(path.extname(parsed.pathname));
    } catch {
      return false;
    }
  }

  private deriveReplyMediaFileName(rawUrl: string): string | undefined {
    const referencePath = this.extractReplyMediaPath(rawUrl);
    if (!referencePath) {
      return undefined;
    }

    const baseName = path.basename(referencePath);
    if (!baseName || baseName === "/" || baseName === ".") {
      return undefined;
    }

    try {
      return decodeURIComponent(baseName);
    } catch {
      return baseName;
    }
  }

  private extractReplyMediaPath(rawUrl: string): string | null {
    if (rawUrl.startsWith("/")) {
      return rawUrl;
    }

    try {
      const parsed = new URL(rawUrl);
      const fsPath = parsed.searchParams.get("path");
      if (fsPath) {
        return fsPath;
      }

      return parsed.pathname;
    } catch {
      return null;
    }
  }

  private isFsProxyUrl(rawUrl: string): boolean {
    try {
      const parsed = new URL(rawUrl);
      return parsed.pathname === "/v1/fs" && parsed.searchParams.has("path");
    } catch {
      return false;
    }
  }

  private cleanReplyText(content: string, matchedToken: string): string {
    return content
      .replace(matchedToken, "")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
  }
}
