/**
 * Quick test: can we reach the TOS WebSocket at all?
 * Run: node scripts/tos_ws_test.mjs
 */
import { WebSocket } from "ws";

const url = "wss://thinkorswim-services.schwab.com/Services/WsJson";
console.log(`Connecting to ${url} …`);

const ws = new WebSocket(url);

ws.on("open",    ()      => console.log("✅ Connected! Server accepted the WebSocket."));
ws.on("message", (data)  => console.log("📨 Message received:", data.toString().slice(0, 200)));
ws.on("close",   (code, reason) => console.log(`🔌 Closed — code: ${code}, reason: ${reason.toString() || "(none)"}`));
ws.on("error",   (err)   => console.log("❌ Error:", err.message));

setTimeout(() => {
  console.log("⏱ 10s timeout reached — closing.");
  ws.close();
  process.exit(0);
}, 10000);
