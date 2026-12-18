import { chromium, type Page } from "@playwright/test";
import { spawn } from "node:child_process";
import { randomInt } from "node:crypto";
import { readFile } from "node:fs/promises";
import { createInterface } from "node:readline";

/** 测试页和调试连接分别经 SSH 的回环转发，宿主桌面不需要对局域网开放。 */
export async function withWindowsEdge(host: string, url: string, use: (page: Page) => Promise<void>) {
  if (!/^[a-z0-9][a-z0-9._-]*$/i.test(host)) throw new Error("请使用 SSH 主机别名");
  const observer = new URL(url);
  if (observer.hostname !== "127.0.0.1" || !observer.port) throw new Error("需要本地临时 Observer 地址");
  const port = randomInt(20000, 30000);
  const forward = (p: string | number) => `127.0.0.1:${p}:127.0.0.1:${p}`;
  const source = await readFile(new URL("./launch-edge.mjs", import.meta.url));
  const ssh = spawn("ssh", [
    "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ExitOnForwardFailure=yes",
    "-R", forward(observer.port), "-L", forward(port), host, "node --input-type=module - " + port,
  ]);
  let diagnostics = "";
  ssh.on("error", error => { diagnostics += error.message; });
  const closed = new Promise<number | null>(resolve => ssh.once("close", resolve));
  ssh.stderr.setEncoding("utf8").on("data", chunk => { diagnostics += chunk; });
  ssh.stdin.on("error", error => { diagnostics += error.message; });
  ssh.stdin.end(source);
  const lines = createInterface({ input: ssh.stdout });
  const deadline = setTimeout(() => ssh.kill(), 25000);
  try {
    for await (const line of lines) {
      if (!line.startsWith(`ws://127.0.0.1:${port}/devtools/browser/`)) continue;
      const browser = await chromium.connectOverCDP(line, { timeout: 10000 });
      clearTimeout(deadline);
      try {
        const page = await browser.newPage({ locale: "zh-CN", deviceScaleFactor: 1.25 });
        const info = await page.evaluate(() => ({
          platform: navigator.platform, agent: navigator.userAgent, scale: devicePixelRatio,
        }));
        if (info.platform !== "Win32" || !info.agent.includes("Edg/") || info.scale !== 1.25) {
          throw new Error("需要像素比为 1.25 的 Windows Edge");
        }
        console.log("Windows Edge", browser.version(), info.platform, info.scale);
        await use(page);
      } finally {
        const timer = setTimeout(() => ssh.kill(), 15000);
        try {
          const session = await browser.newBrowserCDPSession();
          await session.send("Browser.close");
          if (await closed !== 0) throw new Error("远端 Edge 未正常收尾 " + diagnostics);
        } finally {
          clearTimeout(timer);
          await browser.close();
        }
      }
      return;
    }
    await closed;
    throw new Error("无法启动远端 Edge " + diagnostics);
  } finally {
    clearTimeout(deadline);
    ssh.kill();
  }
}
