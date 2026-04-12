import { startWeChatChannel } from "./wechat-channel.ts";

async function main() {
  console.log("[WeChatChannel] Initializing WeChat bridge...");
  const runtime = await startWeChatChannel();
  await runtime.done;
}

main().catch((error) => {
  console.error("[WeChatChannel] Fatal error:", error);
  process.exit(1);
});
