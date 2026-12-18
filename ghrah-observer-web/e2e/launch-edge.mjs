// 由 SSH 通过标准输入交给 Windows Node。只控制本次创建的临时 Edge 配置。
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";

const edge = join(process.env["ProgramFiles(x86)"], "Microsoft", "Edge", "Application", "msedge.exe");
const profile = await mkdtemp(join(tmpdir(), "ghrah-observer-edge-"));
try {
  const browser = spawn(edge, [
    "--user-data-dir=" + profile, "--headless=new", "--no-first-run", "--no-default-browser-check",
    "--disable-background-networking", "--remote-debugging-address=127.0.0.1",
    "--remote-debugging-port=" + process.argv[2], "about:blank",
  ], { stdio: ["ignore", "ignore", "pipe"] });
  // 只报告当前子进程自己发布的地址。SSH 意外断开也要限时回收。
  createInterface({ input: browser.stderr }).on("line", line => {
    const address = line.match(/^DevTools listening on (ws:\/\/127\.0\.0\.1:\d+\/devtools\/browser\/[a-f0-9-]+)/i);
    if (address) console.log(address[1]);
  });
  const watchdog = setTimeout(() => browser.kill(), 140000);
  try {
    const [code] = await once(browser, "close");
    if (code !== 0) throw new Error("Edge 意外退出 " + code);
  } finally {
    clearTimeout(watchdog);
  }
} finally {
  await rm(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 250 });
}
