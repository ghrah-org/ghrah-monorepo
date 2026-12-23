import { templateMember } from "./template-member.ts";
import { expect, test } from "@playwright/test";
import { execFile } from "node:child_process";
import { mkdir, mkdtemp, readFile, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import { root, start, writeAgentconfManifest } from "./observer-runtime.ts";

const execute = promisify(execFile);
const conversation = { package: "ghrah.core", version: "0.1.0", member: "conversation", kind: "operation" };

test("Room 上传、复制并粘贴图片，受管 Agent 收到附件且重启可回读", async ({ page, request, context }) => {
  test.setTimeout(60_000);
  page.setDefaultTimeout(8000);
  const directory = await mkdtemp(join(tmpdir(), "ghrah-room-attachments-"));
  const database = join(directory, "agentconf.db");
  const socket = join(directory, "control.sock");
  const prompts: { messages: { role: string; content: unknown }[] }[] = [];
  const model = createServer(async (incoming, response) => {
    if (incoming.method !== "POST" || incoming.url !== "/v1/chat/completions") {
      response.writeHead(404).end();
      return;
    }
    try {
      let raw = "";
      for await (const part of incoming) raw += part;
      prompts.push(JSON.parse(raw));
      response.writeHead(200, { "Content-Type": "application/json" })
        .end(JSON.stringify({ choices: [{ message: { content: "已收到本轮附件" } }] }));
    } catch {
      response.writeHead(400).end();
    }
  });
  let runtime: Awaited<ReturnType<typeof start>> | undefined;

  try {
    await new Promise<void>((resolve, reject) => {
      model.once("error", reject);
      model.listen(0, "127.0.0.1", resolve);
    });
    const address = model.address();
    if (!address || typeof address === "string") throw new Error("缺少测试模型地址");
    await execute(join(root, ".venv/bin/python"), ["-c", `
import sys
from pathlib import Path
from agentconf import AgentsConfig
from agentconf.models.capabilities import LLMCapabilities
from agentconf.models.capability_profile import CapabilityProfile
with AgentsConfig(Path(sys.argv[1])) as config:
    config.create_provider("attachments", "openai", sys.argv[2])
    capability = config.catalog_create(CapabilityProfile.from_capabilities(
        model_key="local/attachment-fixture", display_name="附件测试模型", model_type="llm",
        capabilities=LLMCapabilities(supports_vision=True, input_modalities=["text", "image"]),
    ))
    config.create_model_endpoint(
        "attachments", "test-vision", "image-fixture", "openai.chat_completions",
        capabilities_key=capability.model_key,
    )
`, database, `http://127.0.0.1:${address.port}/v1`]);
    const workspace = join(directory, "workspace");
    await mkdir(workspace);
    const manifest = await writeAgentconfManifest(directory, database);
    runtime = await start(manifest, socket);

    const post = (path: string, data: object) => request.post(`${runtime!.url}/api/${path}`, { data });
    async function call(path: string, data: object) {
      const response = await post(path, data);
      expect(response.ok(), await response.text()).toBe(true);
      return response.json();
    }
    const subject = (path: string, args: object) => call(`subject/project/${path}`, args);
    const { project_id } = await subject("project-create", { request_id: "project", name: "附件项目" });
    const other = await subject("project-create", { request_id: "foreign", name: "其他项目" });
    await subject("workspace-attach", {
      project_id, request_id: "workspace", name: "工作区", path: workspace, expected_revision: 0,
    });
    const template = await call("subject/agent-templates/create", {
      request_id: "template",
      config: { metadata: { namespace: "e2e", name: "attachments" }, model: { endpoint_name: "test-vision" }, available_members: [conversation].map(templateMember) },
    });
    const { agent_id } = await subject("project-agent-create", {
      project_id, request_id: "agent", name: "图像助理", template_id: template.template_id,
      template_revision: 1, abilities: [conversation],
    });
    const { room_id } = await subject("room-create", { project_id, request_id: "room", name: "附件讨论" });
    const second = await subject("room-create", { project_id, request_id: "second", name: "另一房间" });
    const foreign = await subject("room-create", { project_id: other.project_id, request_id: "foreign-room", name: "跨项目" });
    const scope = { project_id, room_id };
    await subject("room-member-add", { ...scope, agent_id, expected_revision: 0 });
    await subject("room-member-add", { project_id, room_id: second.room_id, agent_id, expected_revision: 0 });
    expect((await subject("project-agent-start", { project_id, agent_id })).phase).toBe("ready");

    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await page.goto(runtime.url);
    await page.getByRole("button", { name: "附件项目", exact: true }).click();
    const sidebar = page.getByRole("region", { name: "Room 导航" });
    await sidebar.locator(".room-list-row").filter({ hasText: "附件讨论" }).click();
    const room = page.getByRole("region", { name: "Project Room 聊天" });
    const composer = room.locator(".room-message-input");
    const editor = room.getByLabel("消息", { exact: true });
    const recipient = room.getByLabel("收件 Agent");
    await expect(recipient).toHaveValue(agent_id);
    const png = await page.evaluate(() => {
      const canvas = document.createElement("canvas");
      canvas.width = 192;
      canvas.height = 192;
      const brush = canvas.getContext("2d")!;
      const pixels = brush.createImageData(canvas.width, canvas.height);
      let color = 0x12345678;
      for (let index = 0; index < pixels.data.length; index += 4) {
        color ^= color << 13;
        color ^= color >>> 17;
        color ^= color << 5;
        pixels.data[index] = color & 255;
        pixels.data[index + 1] = (color >>> 8) & 255;
        pixels.data[index + 2] = (color >>> 16) & 255;
        pixels.data[index + 3] = 255;
      }
      brush.putImageData(pixels, 0, 0);
      brush.fillStyle = "rgb(37, 123, 200)";
      brush.fillRect(0, 0, 1, 1);
      return canvas.toDataURL("image/png").split(",")[1]!;
    });
    expect(Buffer.from(png, "base64").length).toBeGreaterThan(64 * 1024);
    const uploads = room.getByRole("region", { name: "附件草稿" });
    const input = composer.locator('input[type="file"]');
    const attach = composer.getByRole("button", { name: "添加附件", exact: true });
    await expect(attach).toHaveText("+");
    expect((await attach.boundingBox())!.x).toBeLessThan((await recipient.boundingBox())!.x);
    const [fileChooser] = await Promise.all([page.waitForEvent("filechooser"), attach.click()]);
    await fileChooser.setFiles({ name: "色块.png", mimeType: "image/png", buffer: Buffer.from(png, "base64") });

    const draftImage = uploads.getByRole("img", { name: "色块.png" });
    async function copyImage(image: typeof draftImage) {
      await image.click({ button: "right" });
      const menu = room.getByRole("button", { name: "复制图像", exact: true });
      await expect(menu).toBeVisible();
      await menu.click();
      await expect(room.getByText("已复制图像。", { exact: true })).toBeVisible();
      const pixel = await page.evaluate(async () => {
        const images = await navigator.clipboard.read();
        const image = images.find((candidate) => candidate.types.includes("image/png"))!;
        const bitmap = await createImageBitmap(await image.getType("image/png"));
        const canvas = document.createElement("canvas");
        canvas.width = bitmap.width;
        canvas.height = bitmap.height;
        const painter = canvas.getContext("2d")!;
        painter.drawImage(bitmap, 0, 0);
        return [...painter.getImageData(0, 0, 1, 1).data];
      });
      expect(pixel).toEqual([37, 123, 200, 255]);
    }
    await draftImage.press("Enter");
    const copyAction = room.getByRole("button", { name: "复制图像", exact: true });
    await expect(copyAction).toBeFocused();
    await copyAction.press("Escape");
    await expect(draftImage).toBeFocused();
    await copyImage(draftImage);
    await editor.press("Control+v");
    await expect(uploads.getByRole("img")).toHaveCount(2);
    const removePasted = uploads.getByRole("button", { name: /移除附件(?! 色块)/ });
    await expect(removePasted).toHaveText("×");
    await removePasted.click();
    await expect(uploads.getByRole("img")).toHaveCount(1);

    // 服务已提交但连接断开。浏览器应自动按原预约核对，成功后不再提供重传入口。
    const lost: string[] = [];
    await page.route("**/attachment-upload?**", async route => {
      const response = await route.fetch();
      expect(response.ok()).toBe(true);
      lost.push((await response.json()).attachment_id);
      await route.abort("connectionreset");
    });
    const confirmed = page.waitForResponse(response =>
      response.url().endsWith("/project-room/attachment-read")
      && response.request().postDataJSON().attachment_id === lost[0]);
    await input.setInputFiles({ name: "断线.txt", mimeType: "text/plain", buffer: Buffer.from("once") });
    expect((await confirmed).ok()).toBe(true);
    await expect(uploads.getByRole("progressbar")).toHaveCount(0);
    await expect(uploads.getByRole("button", { name: "重试上传" })).toHaveCount(0);
    const retained = await call("project-room/attachment-read", { ...scope, attachment_id: lost[0] });
    expect(Buffer.from(retained.data, "base64").toString()).toBe("once");
    await uploads.getByRole("button", { name: "移除附件 断线.txt", exact: true }).click();
    expect(lost).toHaveLength(1);
    await page.unroute("**/attachment-upload?**");

    // 若首次查证也断线，手动重试仍只查原预约，不能产生第二次上传。
    const checked: string[] = [];
    await page.route("**/project-room/attachment-read", async route => {
      checked.push(route.request().postDataJSON().attachment_id);
      if (checked.length === 1) return route.abort("connectionreset");
      await route.continue();
    });
    let uploadsStarted = 0;
    let reservation = "";
    await page.route("**/attachment-upload?**", async route => {
      uploadsStarted++;
      reservation = new URL(route.request().url()).searchParams.get("upload_token")!;
      const response = await route.fetch();
      expect((await response.json()).attachment_id).toBe(reservation);
      await route.abort("connectionreset");
    });
    await input.setInputFiles({ name: "查证.txt", mimeType: "text/plain", buffer: Buffer.from("check") });
    const retry = uploads.getByRole("button", { name: "重试上传", exact: true });
    await expect(retry).toBeVisible();
    await retry.click();
    await expect(uploads.getByRole("progressbar")).toHaveCount(0);
    await expect(retry).toHaveCount(0);
    expect(checked).toEqual([reservation, reservation]);
    expect(uploadsStarted).toBe(1);
    await uploads.getByRole("button", { name: "移除附件 查证.txt", exact: true }).click();
    await page.unroute("**/attachment-upload?**");
    await page.unroute("**/project-room/attachment-read");

    // 服务从未收到正文，原号查无成品，允许重新预约。
    await page.route("**/attachment-upload?**", (route) => route.fulfill({ status: 503 }), { times: 1 });
    await input.setInputFiles({ name: "重试.txt", mimeType: "text/plain", buffer: Buffer.from("retry") });
    await expect(retry).toBeVisible();
    const retried = page.waitForResponse((event) =>
      event.url().includes("/attachment-upload?"));
    await retry.click();
    const retryResponse = await retried;
    expect(retryResponse.ok(), await retryResponse.text()).toBe(true);
    await expect(retry).toHaveCount(0);
    await uploads.getByRole("button", { name: "移除附件 重试.txt", exact: true }).click();

    // 成品已提交后丢失回包，前端应只按原编号回读，不能重发文件。
    let attempts = 0;
    await page.route("**/attachment-upload?**", async (route) => {
      attempts++;
      const result = await route.fetch();
      expect(result.ok()).toBe(true);
      await route.fulfill({ status: 503 });
    });
    const fileText = "附件中的实际内容\n" + "a".repeat(33_000);
    const dropped = await page.evaluateHandle((content) => {
      const data = new DataTransfer();
      data.items.add(new File([content], "说明.txt", { type: "text/plain" }));
      return data;
    }, fileText);
    await composer.dispatchEvent("drop", { dataTransfer: dropped });
    await dropped.dispose();
    await expect(uploads.getByText("说明.txt", { exact: true })).toBeVisible();
    await expect(uploads.getByRole("progressbar")).toHaveCount(0);
    await expect(retry).toHaveCount(0);
    expect(attempts).toBe(1);
    await page.unroute("**/attachment-upload?**");

    await sidebar.locator(".room-list-row").filter({ hasText: "另一房间" }).click();
    await expect(uploads).toHaveCount(0);
    await page.getByRole("tab", { name: "附件讨论", exact: true }).click();
    await expect(uploads.getByRole("img", { name: "色块.png" })).toBeVisible();
    await editor.fill("看图并读附件");
    const delivered = page.waitForResponse((response) => response.url().endsWith("/project-room/messages"));
    await composer.getByRole("button", { name: "发送", exact: true }).click();
    const response = await delivered;
    expect(response.ok(), await response.text()).toBe(true);
    const payload = response.request().postDataJSON();
    const receipt = await response.json();
    await expect(room.locator(".tc-last")).toHaveText("已收到本轮附件");
    expect(prompts[0]?.messages.at(-1)?.content).toEqual([
      { type: "text", text: "看图并读附件" },
      { type: "image_url", image_url: { url: `data:image/png;base64,${png}` } },
      { type: "text", text: `附件 说明.txt\n${fileText}` },
    ]);
    expect((await call("project-room/messages", payload)).created).toBe(false);
    expect((await post("project-room/messages", {
      ...payload, blocks: [...payload.blocks].reverse(),
    })).status()).toBe(409);
    const attachment_id = payload.blocks[1].attachment_id;
    for (const address of [
      { project_id, room_id: second.room_id },
      { project_id: other.project_id, room_id: foreign.room_id },
    ]) {
      expect((await post("project-room/attachment-read", { ...address, attachment_id })).status()).toBe(404);
    }
    expect((await post("project-room/messages", { ...payload, room_id: second.room_id,
      client_request_id: "foreign-scope" })).status()).toBe(404);

    const persisted = room.getByRole("region", { name: "聊天记录" });
    await expect(persisted.getByRole("img", { name: "色块.png" })).toBeVisible();
    await input.setInputFiles({ name: "仅图.png", mimeType: "image/png", buffer: Buffer.from(png, "base64") });
    await expect(uploads.getByRole("img", { name: "仅图.png" })).toBeVisible();
    await composer.getByRole("button", { name: "发送", exact: true }).click();
    await expect(room.locator(".tc-last")).toHaveCount(2);
    expect(prompts[1]?.messages.at(-1)?.content).toEqual([
      { type: "image_url", image_url: { url: `data:image/png;base64,${png}` } },
    ]);

    await page.reload();
    await expect(persisted.getByRole("img", { name: "色块.png" })).toBeVisible();
    await subject("room-archive", { ...scope, expected_revision: 1 });
    const forbidden = await post("project-room/attachment-reserve", scope);
    expect(forbidden.status()).toBe(409);
    await expect(editor).toBeDisabled();

    const direct = new URL(page.url());
    await runtime.stop();
    runtime = undefined;
    runtime = await start(manifest, socket);
    await page.goto(new URL(direct.pathname + direct.search, runtime.url).href);
    await copyImage(persisted.getByRole("img", { name: "色块.png" }));
    const downloaded = page.waitForEvent("download");
    await persisted.getByRole("button", { name: "下载 说明.txt" }).click();
    const file = await downloaded;
    expect(file.suggestedFilename()).toBe("说明.txt");
    expect(await readFile((await file.path())!, "utf8")).toBe(fileText);
    expect((await call("project-room/transcript", scope)).turns[0].delivery_id).toBe(receipt.deliveries[0].delivery_id);
    expect(prompts).toHaveLength(2);
  } finally {
    await runtime?.stop();
    await new Promise<void>((resolve) => model.close(() => resolve()));
    await rm(directory, { recursive: true, force: true });
  }
});
