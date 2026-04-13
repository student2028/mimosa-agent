import * as dotenv from "dotenv";
import * as fs from "node:fs/promises";
import * as os from "node:os";
import * as path from "node:path";
import { fileURLToPath } from "node:url";

import { CortexApiClient } from "../channels/cortex-client.ts";
import { CortexWeChatAgent } from "./cortex-wechat-agent.ts";

dotenv.config();

const WECHAT_DIR = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_NOTIFICATION_QUEUE_FILE = path.join(
  WECHAT_DIR,
  "data",
  "notify_queue.json"
);
const DEFAULT_NOTIFICATION_POLL_INTERVAL_MS = 3_000;
const DEFAULT_WEIXIN_BASE_URL = "https://ilinkai.weixin.qq.com";
const DEFAULT_WEIXIN_CDN_BASE_URL = "https://novac2c.cdn.weixin.qq.com/c2c";

type WeixinReplyMessage =
  | string
  | {
      text?: string;
      media?: {
        type: "image" | "video" | "file";
        url: string;
        fileName?: string;
      };
    };

export type WeixinBotLike = {
  sendMessage(message: WeixinReplyMessage): Promise<void>;
};

type WeixinSdkLike = {
  isLoggedIn(): boolean;
  login(opts?: { log?: (msg: string) => void }): Promise<string>;
  start(
    agent: CortexWeChatAgent,
    opts?: { log?: (msg: string) => void; abortSignal?: AbortSignal }
  ): Promise<unknown>;
  createManagedBot?: (opts?: { log?: (msg: string) => void }) => Promise<WeixinBotLike>;
};

type CortexClientLike = ConstructorParameters<typeof CortexWeChatAgent>[0]["cortexClient"];

type FetchPolyfillGlobals = typeof globalThis & {
  fetch?: typeof fetch;
  Headers?: typeof Headers;
  Request?: typeof Request;
  Response?: typeof Response;
};

type WeChatNotificationItem = {
  id: string;
  title: string;
  content: string;
  created_at: number;
};

type StoredWeixinAccount = {
  accountId: string;
  baseUrl: string;
  cdnBaseUrl: string;
  token?: string;
  userId: string;
};

export interface StartWeChatChannelOptions {
  sdk?: WeixinSdkLike;
  cortexClient?: CortexClientLike;
  log?: (message: string) => void;
  abortSignal?: AbortSignal;
  notificationQueueFile?: string;
  notificationPollIntervalMs?: number;
}

export interface WeChatChannelRuntime {
  bot: WeixinBotLike;
  done: Promise<unknown>;
  processNotificationQueue(): Promise<boolean>;
  stop(): void;
}

let activeWeChatBot: WeixinBotLike | null = null;

export function getActiveWeChatBot(): WeixinBotLike | null {
  return activeWeChatBot;
}

export async function ensureFetchPolyfill(): Promise<void> {
  const globals = globalThis as FetchPolyfillGlobals;

  if (
    typeof globals.fetch !== "undefined" &&
    typeof globals.Headers !== "undefined" &&
    typeof globals.Request !== "undefined" &&
    typeof globals.Response !== "undefined"
  ) {
    return;
  }

  const undici = await import("undici");
  globals.fetch ??= undici.fetch as unknown as typeof fetch;
  globals.Headers ??= undici.Headers as unknown as typeof Headers;
  globals.Request ??= undici.Request as unknown as typeof Request;
  globals.Response ??= undici.Response as unknown as typeof Response;
}

async function loadDefaultSdk(): Promise<WeixinSdkLike> {
  const sdk = await import("weixin-agent-sdk");
  return {
    isLoggedIn: sdk.isLoggedIn,
    login: sdk.login,
    start: sdk.start,
    async createManagedBot(options = {}) {
      return createManagedBotFromStoredAccount(
        sdk as {
          Bot: new (params: StoredWeixinAccount) => WeixinBotLike;
        },
        options.log ?? console.log
      );
    },
  };
}

function resolveStateDir(): string {
  return (
    process.env.MIMOSA_STATE_DIR?.trim() ||
    process.env.OPENCLAW_STATE_DIR?.trim() ||
    process.env.CLAWDBOT_STATE_DIR?.trim() ||
    path.join(os.homedir(), ".mimosa")
  );
}

function resolveWeixinStateDir(): string {
  const baseDir = resolveStateDir();
  return path.join(baseDir, "mimosa-weixin");
}

function resolveLegacyWeixinStateDir(): string {
  return path.join(resolveStateDir(), "openclaw-weixin");
}

function resolveAccountIndexPath(): string {
  return path.join(resolveWeixinStateDir(), "accounts.json");
}

function resolveAccountsDir(): string {
  return path.join(resolveWeixinStateDir(), "accounts");
}

function normalizeAccountId(raw: string): string {
  return raw.trim().toLowerCase().replace(/[@.]/g, "-");
}

function deriveRawAccountId(normalizedId: string): string | undefined {
  if (normalizedId.endsWith("-im-bot")) {
    return `${normalizedId.slice(0, -7)}@im.bot`;
  }

  if (normalizedId.endsWith("-im-wechat")) {
    return `${normalizedId.slice(0, -10)}@im.wechat`;
  }

  return undefined;
}

async function readJsonObjectFile<T extends Record<string, unknown>>(
  filePath: string
): Promise<T | null> {
  try {
    const raw = await fs.readFile(filePath, "utf-8");
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as T)
      : null;
  } catch {
    return null;
  }
}

async function readJsonArrayFile<T>(filePath: string): Promise<T[]> {
  try {
    const raw = await fs.readFile(filePath, "utf-8");
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as T[]) : [];
  } catch {
    return [];
  }
}

async function writeJsonArrayFile(filePath: string, items: unknown[]): Promise<void> {
  await fs.mkdir(path.dirname(filePath), { recursive: true });
  const tempFilePath = `${filePath}.${process.pid}.${Date.now()}.tmp`;
  await fs.writeFile(tempFilePath, JSON.stringify(items, null, 2), "utf-8");
  await fs.rename(tempFilePath, filePath);
}

async function listStoredWeixinAccountIds(): Promise<string[]> {
  try {
    const raw = await fs.readFile(resolveAccountIndexPath(), "utf-8");
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed)
      ? parsed.filter((value): value is string => typeof value === "string" && value.trim() !== "")
      : [];
  } catch {
    try {
      const raw = await fs.readFile(
        path.join(resolveLegacyWeixinStateDir(), "accounts.json"),
        "utf-8"
      );
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed)
        ? parsed.filter((value): value is string => typeof value === "string" && value.trim() !== "")
        : [];
    } catch {
      return [];
    }
  }
}

async function loadStoredWeixinAccountRecord(
  normalizedAccountId: string
): Promise<Record<string, unknown> | null> {
  const primary = await readJsonObjectFile<Record<string, unknown>>(
    path.join(resolveAccountsDir(), `${normalizedAccountId}.json`)
  );
  if (primary) {
    return primary;
  }

  const legacy = await readJsonObjectFile<Record<string, unknown>>(
    path.join(resolveLegacyWeixinStateDir(), "accounts", `${normalizedAccountId}.json`)
  );
  if (legacy) {
    return legacy;
  }

  const rawAccountId = deriveRawAccountId(normalizedAccountId);
  if (!rawAccountId) {
    return null;
  }

  const rawPrimary = await readJsonObjectFile<Record<string, unknown>>(
    path.join(resolveAccountsDir(), `${rawAccountId}.json`)
  );
  if (rawPrimary) {
    return rawPrimary;
  }

  return readJsonObjectFile<Record<string, unknown>>(
    path.join(resolveLegacyWeixinStateDir(), "accounts", `${rawAccountId}.json`)
  );
}

async function resolveStoredWeixinAccount(
  log: (message: string) => void
): Promise<StoredWeixinAccount> {
  const accountIds = await listStoredWeixinAccountIds();
  if (accountIds.length === 0) {
    throw new Error("没有已登录的账号，请先运行 login");
  }

  const selectedAccountId = normalizeAccountId(accountIds[0] ?? "");
  if (accountIds.length > 1) {
    log(`[weixin] 检测到多个账号，使用第一个: ${selectedAccountId}`);
  }

  const accountRecord = await loadStoredWeixinAccountRecord(selectedAccountId);
  const token =
    typeof accountRecord?.token === "string" && accountRecord.token.trim()
      ? accountRecord.token.trim()
      : undefined;
  const userId =
    typeof accountRecord?.userId === "string" && accountRecord.userId.trim()
      ? accountRecord.userId.trim()
      : "";
  const baseUrl =
    typeof accountRecord?.baseUrl === "string" && accountRecord.baseUrl.trim()
      ? accountRecord.baseUrl.trim()
      : DEFAULT_WEIXIN_BASE_URL;

  if (!token) {
    throw new Error(`账号 ${selectedAccountId} 未配置 (缺少 token)，请先运行 login`);
  }

  if (!userId) {
    throw new Error(`账号 ${selectedAccountId} 没有关联的用户 ID，请重新运行 login`);
  }

  return {
    accountId: selectedAccountId,
    baseUrl,
    cdnBaseUrl: DEFAULT_WEIXIN_CDN_BASE_URL,
    token,
    userId,
  };
}

async function createManagedBotFromStoredAccount(
  sdk: { Bot: new (params: StoredWeixinAccount) => WeixinBotLike },
  log: (message: string) => void
): Promise<WeixinBotLike> {
  const account = await resolveStoredWeixinAccount(log);
  return new sdk.Bot(account);
}

function formatNotificationMessage(item: WeChatNotificationItem): string {
  const title = item.title.trim();
  const content = item.content.trim();

  if (title && content) {
    return `【${title}】\n${content}`;
  }

  return title || content;
}

function formatError(error: unknown): string {
  if (error instanceof Error) {
    return error.message;
  }

  return String(error);
}

type PromiseState<T> =
  | { status: "pending" }
  | { status: "fulfilled"; value: T }
  | { status: "rejected"; reason: unknown };

async function settleSoon<T>(promise: Promise<T>): Promise<PromiseState<T>> {
  return Promise.race([
    promise
      .then((value): PromiseState<T> => ({ status: "fulfilled", value }))
      .catch((reason): PromiseState<T> => ({ status: "rejected", reason })),
    new Promise<PromiseState<T>>((resolve) => {
      setTimeout(() => resolve({ status: "pending" }), 0);
    }),
  ]);
}

export async function startWeChatChannel(
  options: StartWeChatChannelOptions = {}
): Promise<WeChatChannelRuntime> {
  const log = options.log ?? console.log;
  const sdk = options.sdk ?? (await loadDefaultSdk());
  const apiBase = process.env.CORTEX_API_BASE || "http://127.0.0.1:8000";
  const notificationQueueFile =
    options.notificationQueueFile ?? DEFAULT_NOTIFICATION_QUEUE_FILE;
  const notificationPollIntervalMs = Math.max(
    250,
    options.notificationPollIntervalMs ?? DEFAULT_NOTIFICATION_POLL_INTERVAL_MS
  );

  await ensureFetchPolyfill();
  const cortexClient = options.cortexClient ?? new CortexApiClient({ apiBase });
  const agent = new CortexWeChatAgent({ cortexClient, log });

  if (!sdk.isLoggedIn()) {
    log("[WeChatChannel] No active login, starting QR login...");
    await sdk.login({ log });
  }

  const managedBot = sdk.createManagedBot
    ? await sdk.createManagedBot({ log })
    : null;

  const internalAbortController = options.abortSignal
    ? null
    : new AbortController();
  const startAbortSignal = options.abortSignal ?? internalAbortController?.signal;
  let processingNotificationQueue = false;
  let stopped = false;
  let activeBot = managedBot;

  const processNotificationQueue = async (): Promise<boolean> => {
    if (processingNotificationQueue || !activeBot) {
      return false;
    }

    processingNotificationQueue = true;
    try {
      const queue = await readJsonArrayFile<WeChatNotificationItem>(
        notificationQueueFile
      );
      if (queue.length === 0) {
        return false;
      }

      const [nextItem, ...rest] = queue;
      if (!nextItem) {
        return false;
      }

      const message = formatNotificationMessage(nextItem);
      if (!message) {
        await writeJsonArrayFile(notificationQueueFile, rest);
        return true;
      }

      await activeBot.sendMessage(message);
      await writeJsonArrayFile(notificationQueueFile, rest);
      log(`[WeChatChannel] proactive notification sent id=${nextItem.id}`);
      return true;
    } catch (error) {
      log(
        `[WeChatChannel] Failed to process notification queue: ${formatError(error)}`
      );
      return false;
    } finally {
      processingNotificationQueue = false;
    }
  };

  const notificationTimer = setInterval(() => {
    void processNotificationQueue();
  }, notificationPollIntervalMs);
  notificationTimer.unref?.();

  const cleanup = () => {
    if (stopped) {
      return;
    }

    stopped = true;
    clearInterval(notificationTimer);
    if (internalAbortController && !internalAbortController.signal.aborted) {
      internalAbortController.abort();
    }
    if (activeWeChatBot === activeBot) {
      activeWeChatBot = null;
    }
  };

  log(`[WeChatChannel] Connecting Cortex to WeChat via ${apiBase}`);
  const botLoop = Promise.resolve().then(() =>
    sdk.start(agent, {
      log,
      abortSignal: startAbortSignal,
    })
  );

  const startState = await settleSoon(botLoop);
  if (startState.status === "rejected") {
    cleanup();
    throw startState.reason;
  }

  if (!activeBot) {
    if (
      startState.status === "fulfilled" &&
      startState.value &&
      typeof startState.value === "object" &&
      typeof (startState.value as WeixinBotLike).sendMessage === "function"
    ) {
      activeBot = startState.value as WeixinBotLike;
    } else {
      cleanup();
      throw new Error("WeChat SDK did not provide a proactive bot instance");
    }
  }

  activeWeChatBot = activeBot;
  const done = botLoop.finally(() => {
    cleanup();
  });
  void done.catch((error) => {
    log(`[WeChatChannel] Bot loop exited with error: ${formatError(error)}`);
  });

  return {
    bot: activeBot,
    done,
    processNotificationQueue,
    stop: cleanup,
  };
}
