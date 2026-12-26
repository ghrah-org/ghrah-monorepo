// SPDX-License-Identifier: Apache-2.0
// 以启动页的内联 SVG 为原稿。仅更新图标时需要 librsvg 的 rsvg-convert。
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";

const page = readFileSync(new URL("../startup/index.html", import.meta.url), "utf8");
const svg = page.match(/<svg id="app-icon"[^>]*>.*?<\/svg>/s)?.[0];
if (!svg) throw new Error("启动页缺少 app-icon 矢量图标");

const icons = new URL("../src-tauri/icons/", import.meta.url);
const frames = new Map();
function png(size) {
  if (!frames.has(size)) {
    frames.set(size, execFileSync("rsvg-convert", ["-w", String(size), "-h", String(size)], { input: svg }));
  }
  return frames.get(size);
}

// ICO 目录使用小端偏移，宽高为 0 代表 256 像素。
const sizes = [16, 24, 32, 48, 64, 128, 256];
const directory = Buffer.alloc(6 + 16 * sizes.length);
directory.writeUInt16LE(1, 2);
directory.writeUInt16LE(sizes.length, 4);
let offset = directory.length;
for (const [i, size] of sizes.entries()) {
  const entry = 6 + 16 * i;
  directory[entry] = directory[entry + 1] = size % 256;
  directory.writeUInt16LE(1, entry + 4);
  directory.writeUInt16LE(32, entry + 6);
  directory.writeUInt32LE(png(size).length, entry + 8);
  directory.writeUInt32LE(offset, entry + 12);
  offset += png(size).length;
}

// ICNS 容器和各帧使用相同的 8 字节头。高分屏与普通屏复用相同像素尺寸的 PNG。
function chunk(type, data) {
  const header = Buffer.alloc(8);
  header.write(type);
  header.writeUInt32BE(data.length + 8, 4);
  return Buffer.concat([header, data]);
}
const mac = {
  icp4: 16, icp5: 32, icp6: 64, ic07: 128, ic08: 256, ic09: 512, ic10: 1024,
  ic11: 32, ic12: 64, ic13: 256, ic14: 512,
};
const images = Object.entries(mac).map(([type, size]) => chunk(type, png(size)));
writeFileSync(new URL("icon.png", icons), png(128));
writeFileSync(new URL("icon.ico", icons), Buffer.concat([directory, ...sizes.map(png)]));
writeFileSync(new URL("icon.icns", icons), chunk("icns", Buffer.concat(images)));
