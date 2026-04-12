/**
 * entry.ts
 *
 * Bootstraps the Feishu Channel standalone application.
 */

import { startFeishuChannel } from "./feishu-channel.ts";

async function main() {
  console.log("🚀 Initializing Feishu Channel bridge...");
  startFeishuChannel();
}

main().catch((err) => {
  console.error("Fatal error:", err);
  process.exit(1);
});
