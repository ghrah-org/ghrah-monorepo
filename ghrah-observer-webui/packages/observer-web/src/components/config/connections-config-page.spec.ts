// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

// @vitest-environment happy-dom

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ConnectionsConfigPage from "./connections-config-page.vue";

const provider = {
  format: "ghrah.agentconf-control.provider.v1",
  id: "p1",
  name: "gateway",
  provider_type: "openai",
  base_url: "https://example.test/v1",
  api_key_configured: true,
  connection_options: { timeout: 30, Authorization: "**********" },
  revision: 1,
  created_at: "2026-11-11T00:00:00+00:00",
  updated_at: "2026-11-11T00:00:00+00:00",
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function error(code: string, status: number) {
  return json({ error: { code, message: code } }, status);
}

describe("ConnectionsConfigPage", () => {
  beforeEach(() => setActivePinia(createPinia()));
  afterEach(() => vi.unstubAllGlobals());

  it("keeps a blank secret and sends masked options back unchanged", async () => {
    const calls: Array<{ method: string; body: unknown }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: { method?: string; body?: string }) => {
        const path = new URL(url).pathname;
        const method = init?.method ?? "GET";
        const body = init?.body ? JSON.parse(init.body) : undefined;
        calls.push({ method, body });
        if (path.endsWith("/status")) {
          return json({ format: "ghrah.agentconf-control.status.v1", schema_version: 6 });
        }
        if (path.endsWith("/references")) {
          return json({
            format: "ghrah.agentconf-control.provider-references.v1",
            id: "p1",
            names: ["chat-main"],
          });
        }
        if (method === "PATCH") return json({ ...provider, revision: 2 });
        if (path.endsWith("/providers/p1")) return json(provider);
        return json({
          format: "ghrah.agentconf-control.providers.v1",
          providers: [provider],
        });
      }),
    );
    const wrapper = mount(ConnectionsConfigPage);
    await flushPromises();
    expect(wrapper.text()).toContain("shared by every project");
    expect(wrapper.text()).toContain("gateway");
    await wrapper.get("[data-testid=connection-list] button").trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("chat-main");
    expect(wrapper.text()).toContain("A secret is already stored.");
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    const patch = calls.find((call) => call.method === "PATCH");
    expect(patch?.body).toMatchObject({
      expected_revision: 1,
      name: "gateway",
      connection_options: { timeout: 30, Authorization: "**********" },
    });
    expect(patch?.body).not.toHaveProperty("api_key");
    await wrapper.get("button.ui-button-danger").trigger("click");
    expect(wrapper.text()).toContain("This record is still referenced.");
    expect(calls.some((call) => call.method === "DELETE")).toBe(false);
    wrapper.unmount();
  });

  it("explains a database that still needs migration", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => error("migration_required", 503)),
    );
    const wrapper = mount(ConnectionsConfigPage);
    await flushPromises();
    expect(wrapper.text()).toContain("agentconf migrate");
    expect(wrapper.find("form").exists()).toBe(false);
    wrapper.unmount();
  });

  it("tests a saved endpoint without sending form data and displays all four checks", async () => {
    const endpoint = {
      format: "ghrah.agentconf-control.endpoint.v1",
      id: "e1",
      name: "chat-main",
      provider_id: provider.id,
      provider_name: provider.name,
      model_name: "stored-model",
      model_type: "llm",
      api_format: "openai.responses",
      revision: 1,
      created_at: provider.created_at,
      updated_at: provider.updated_at,
    };
    const fetchMock = vi.fn(async (url: string, _init?: RequestInit) => {
      const path = new URL(url).pathname;
      if (path.endsWith("/status")) return json({ schema_version: 6 });
      if (path.endsWith("/providers")) return json({ providers: [provider] });
      if (path.endsWith("/endpoints")) return json({ endpoints: [endpoint] });
      if (path.endsWith("/endpoints/e1")) return json(endpoint);
      if (path.endsWith("/endpoints/e1/probe")) {
        return json({
          net: { status: "pass", detail: "HTTP response received", ms: 3 },
          auth: { status: "pass", detail: "Accepted", ms: 3 },
          models: { status: "skip", detail: "List unavailable", ms: 3 },
          infer: { status: "fail", detail: "Model not found", ms: 4 },
          total_ms: 7,
        });
      }
      return json({ capabilities: [] });
    });
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(ConnectionsConfigPage);
    await flushPromises();
    await wrapper
      .findAll("[role=tab]")
      .find((tab) => tab.text() === "Model endpoints")!
      .trigger("click");
    await flushPromises();
    await wrapper.get("[data-testid=connection-list] button").trigger("click");
    await flushPromises();
    await wrapper
      .findAll("button")
      .find((button) => button.text() === "Test endpoint")!
      .trigger("click");
    await flushPromises();

    const probe = fetchMock.mock.calls.find(([url]) => url.endsWith("/endpoints/e1/probe"));
    expect(probe?.[1]?.method).toBe("POST");
    expect(probe?.[1]?.body).toBeUndefined();
    const result = wrapper.get("[data-testid=endpoint-probe-result]");
    expect(result.findAll("dt").map((item) => item.text())).toEqual([
      "Network",
      "Authentication",
      "Model list",
      "Inference",
    ]);
    expect(result.findAll("dd").map((item) => item.text())).toEqual([
      "Passed · 3 ms · HTTP response received",
      "Passed · 3 ms · Accepted",
      "Skipped · 3 ms · List unavailable",
      "Failed · 4 ms · Model not found",
    ]);
    expect(result.text()).toContain("7 ms total");
    wrapper.unmount();
  });

  it("clears the previous list when the newly selected page fails to load", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const path = new URL(url).pathname;
        if (path.endsWith("/status")) {
          return json({ format: "ghrah.agentconf-control.status.v1", schema_version: 6 });
        }
        if (path.endsWith("/providers")) {
          return json({ format: "ghrah.agentconf-control.providers.v1", providers: [provider] });
        }
        return error("unavailable", 503);
      }),
    );
    const wrapper = mount(ConnectionsConfigPage);
    await flushPromises();
    expect(wrapper.text()).toContain("gateway");
    await wrapper
      .findAll("[role=tab]")
      .find((tab) => tab.text() === "Model endpoints")!
      .trigger("click");
    await flushPromises();
    expect(wrapper.text()).not.toContain("gateway");
    expect(wrapper.text()).toContain("Nothing here yet.");
    expect(wrapper.get("[role=alert]").text()).toContain("unavailable");
    wrapper.unmount();
  });

  it("stays on the saved record when refreshing the list fails", async () => {
    let saved = false;
    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: { method?: string; body?: string }) => {
        const path = new URL(url).pathname;
        const method = init?.method ?? "GET";
        calls.push(method);
        if (path.endsWith("/status")) {
          return json({ format: "ghrah.agentconf-control.status.v1", schema_version: 6 });
        }
        if (method === "POST") {
          saved = true;
          return json({ ...provider, name: "fresh" });
        }
        if (saved && method === "GET" && path.endsWith("/providers"))
          return error("unavailable", 503);
        if (path.endsWith("/references")) {
          return json({
            format: "ghrah.agentconf-control.provider-references.v1",
            id: "p1",
            names: [],
          });
        }
        return json({ format: "ghrah.agentconf-control.providers.v1", providers: [] });
      }),
    );
    const wrapper = mount(ConnectionsConfigPage);
    await flushPromises();
    await wrapper
      .findAll("button")
      .find((button) => button.text() === "New")!
      .trigger("click");
    await wrapper.get("[data-testid=connection-name]").setValue("fresh");
    await wrapper.findAll("input")[2]!.setValue("https://example.test/v1");
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect(wrapper.text()).toContain("Saved.");
    expect(wrapper.get("[data-testid=connection-name]").element).toHaveProperty("value", "fresh");
    expect(wrapper.find("[data-testid=connection-list] button").exists()).toBe(false);
    calls.length = 0;
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect(calls).toContain("PATCH");
    expect(calls).not.toContain("POST");
    wrapper.unmount();
  });

  it("explains a duplicate name in the interface language", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: { method?: string }) => {
        if (new URL(url).pathname.endsWith("/status")) {
          return json({ format: "ghrah.agentconf-control.status.v1", schema_version: 6 });
        }
        if ((init?.method ?? "GET") === "POST") {
          return json(
            { error: { code: "already_exists", message: "资源已存在或违反引用约束" } },
            409,
          );
        }
        return json({ format: "ghrah.agentconf-control.providers.v1", providers: [] });
      }),
    );
    const wrapper = mount(ConnectionsConfigPage);
    await flushPromises();
    await wrapper
      .findAll("button")
      .find((button) => button.text() === "New")!
      .trigger("click");
    await wrapper.get("[data-testid=connection-name]").setValue("gateway");
    await wrapper.findAll("input")[2]!.setValue("https://example.test/v1");
    await wrapper.get("form").trigger("submit");
    await flushPromises();
    expect(wrapper.text()).toContain("A record with this name already exists.");
    expect(wrapper.text()).not.toContain("资源已存在或违反引用约束");
    wrapper.unmount();
  });

  it("uses a known API format list and filters capability profiles locally", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const path = new URL(url).pathname;
        if (path.endsWith("/status")) {
          return json({ format: "ghrah.agentconf-control.status.v1", schema_version: 6 });
        }
        if (path.endsWith("/capabilities")) {
          return json({
            format: "ghrah.agentconf-control.capabilities.v1",
            capabilities: [
              {
                model_key: "openai/gpt",
                display_name: "GPT",
                model_type: "llm",
                origin: "upstream",
              },
              {
                model_key: "other/embed",
                display_name: "Embed",
                model_type: "llm",
                origin: "upstream",
              },
            ],
          });
        }
        if (path.endsWith("/providers")) {
          return json({ format: "ghrah.agentconf-control.providers.v1", providers: [provider] });
        }
        return json({ format: "ghrah.agentconf-control.endpoints.v1", endpoints: [] });
      }),
    );
    const wrapper = mount(ConnectionsConfigPage);
    await flushPromises();
    await wrapper
      .findAll("[role=tab]")
      .find((tab) => tab.text() === "Model endpoints")!
      .trigger("click");
    await flushPromises();
    await wrapper
      .findAll("button")
      .find((button) => button.text() === "New")!
      .trigger("click");
    await flushPromises();
    const format = wrapper
      .findAll("select")
      .find((select) => select.text().includes("openai.chat_completions"));
    expect(format).toBeTruthy();
    expect(wrapper.get("form").attributes("role")).toBe("dialog");
    expect(wrapper.get("[data-testid=connection-list]").isVisible()).toBe(true);
    await format!.setValue("custom");
    expect(wrapper.get("form").text()).toContain("Custom");
    expect(wrapper.findAll("button").some((button) => button.text() === "Capability profile")).toBe(
      false,
    );
    expect(wrapper.text()).toContain("GPT");
    const fields = wrapper.findAll("input");
    await fields[fields.length - 1]!.setValue("embed");
    await flushPromises();
    expect(wrapper.text()).toContain("Embed");
    expect(wrapper.text()).not.toContain("GPT");
    wrapper.unmount();
  });

  it("previews an upstream catalog update and does not apply it when cancelled", async () => {
    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: { method?: string }) => {
        const path = new URL(url).pathname;
        calls.push(`${init?.method ?? "GET"} ${path}`);
        if (path.endsWith("/status")) {
          return json({ format: "ghrah.agentconf-control.status.v1", schema_version: 6 });
        }
        if (path.endsWith("/updates/preview")) {
          return json({
            format: "ghrah.agentconf-control.capability-update-preview.v1",
            source: "models.dev",
            source_sha256: "a".repeat(64),
            added_count: 2,
            updatable_count: 1,
            protected_count: 4,
            conflict_count: 0,
            missing_count: 3,
            conflicts: [],
          });
        }
        if (path.endsWith("/capabilities")) {
          return json({ format: "ghrah.agentconf-control.capabilities.v1", capabilities: [] });
        }
        return json({ format: "ghrah.agentconf-control.providers.v1", providers: [] });
      }),
    );
    const wrapper = mount(ConnectionsConfigPage);
    await flushPromises();
    await wrapper
      .findAll("[role=tab]")
      .find((tab) => tab.text() === "Capability catalog")!
      .trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("Nothing here yet.");
    await wrapper
      .findAll("button")
      .find((button) => button.text() === "Update from upstream")!
      .trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("leave 4 protected");
    expect(wrapper.text()).not.toContain("资源");
    await wrapper
      .findAll("button")
      .find((button) => button.text() === "Cancel")!
      .trigger("click");
    expect(calls.some((call) => call.startsWith("POST") && call.endsWith("/updates"))).toBe(false);
    wrapper.unmount();
  });

  it("shows declared model capabilities in a catalog dialog and on the endpoint", async () => {
    const profile = {
      format: "ghrah.agentconf-control.capability.v1",
      model_key: "openai/gpt",
      display_name: "GPT",
      model_type: "llm",
      origin: "upstream",
      capabilities: {
        supports_vision: true,
        max_context_length: 128000,
        input_modalities: ["text", "image"],
      },
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const path = new URL(url).pathname;
        if (path.endsWith("/profile")) return json(profile);
        if (path.endsWith("/status")) {
          return json({ format: "ghrah.agentconf-control.status.v1", schema_version: 6 });
        }
        if (path.endsWith("/capabilities")) {
          return json({
            format: "ghrah.agentconf-control.capabilities.v1",
            capabilities: [
              {
                model_key: "openai/gpt",
                display_name: "GPT",
                model_type: "llm",
                origin: "upstream",
              },
            ],
          });
        }
        if (path.endsWith("/providers")) {
          return json({ format: "ghrah.agentconf-control.providers.v1", providers: [provider] });
        }
        return json({ format: "ghrah.agentconf-control.endpoints.v1", endpoints: [] });
      }),
    );
    const wrapper = mount(ConnectionsConfigPage);
    await flushPromises();
    await wrapper
      .findAll("[role=tab]")
      .find((tab) => tab.text() === "Capability catalog")!
      .trigger("click");
    await flushPromises();
    expect(wrapper.text()).not.toContain("Vision");
    await wrapper.get("[data-testid=connection-list] button").trigger("click");
    await flushPromises();
    const dialog = wrapper.get("[role=dialog]");
    expect(dialog.text()).toContain("GPT");
    expect(dialog.text()).toContain("Vision");
    expect(dialog.text()).toContain("Yes");
    expect(dialog.text()).toContain("128000");
    expect(dialog.text()).toContain("text, image");
    await dialog.get("button").trigger("click");
    await wrapper
      .findAll("[role=tab]")
      .find((tab) => tab.text() === "Model endpoints")!
      .trigger("click");
    await flushPromises();
    await wrapper
      .findAll("button")
      .find((button) => button.text() === "New")!
      .trigger("click");
    await flushPromises();
    const select = wrapper.findAll("select").find((item) => item.text().includes("GPT"));
    expect(select).toBeTruthy();
    await select!.setValue("openai/gpt");
    await flushPromises();
    const shown = wrapper.get("[data-testid=endpoint-capabilities]");
    expect(shown.text()).toContain("Model capabilities");
    expect(shown.text()).toContain("Vision");
    expect(shown.text()).toContain("Max context");
    wrapper.unmount();
  });

  it("shows MCP servers with vendor, secret, ability, search and expandable detail", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const path = new URL(url).pathname;
        if (path.endsWith("/status")) {
          return json({ format: "ghrah.agentconf-control.status.v1", schema_version: 6 });
        }
        if (path.endsWith("/mcp-providers")) {
          return json({
            format: "ghrah.agentconf-control.mcp-providers.v1",
            providers: [
              {
                format: "ghrah.agentconf-control.mcp-provider.v1",
                id: "p1",
                name: "aliyun",
                vendor: "Alibaba Cloud",
                api_key_configured: true,
                default_binding: null,
                revision: 1,
                created_at: "2026-11-24T00:00:00+00:00",
                updated_at: "2026-11-24T00:00:00+00:00",
              },
            ],
          });
        }
        if (path.endsWith("/mcp-servers")) {
          return json({
            format: "ghrah.agentconf-control.mcp-servers.v1",
            servers: [
              {
                format: "ghrah.agentconf-control.mcp-server.v1",
                id: "s1",
                name: "aliyun_mcp",
                transport: "streamable_http",
                revision: 1,
                command: null,
                args: [],
                env: {},
                cwd: null,
                url: "https://example.test/mcp",
                headers: {},
                protocol_version_hint: null,
                options: {},
                connect_timeout: null,
                auth_mode: "provider",
                provider_id: "p1",
                binding_mode: null,
                binding: null,
                reference_configured: true,
                created_at: "2026-11-24T00:00:00+00:00",
                updated_at: "2026-11-24T00:00:00+00:00",
              },
            ],
          });
        }
        if (path.endsWith("/ability-packages")) {
          return json({
            format: "ghrah.ability-control.packages.v1",
            installed_available: true,
            packages: [{ namespace: "mcp", name: "aliyun_mcp", version: "0.0.1" }],
          });
        }
        return json({
          format: "ghrah.ability-control.package-version.v1",
          namespace: "mcp",
          name: "aliyun_mcp",
          full_name: "mcp.aliyun_mcp",
          version: "0.0.1",
          origin: "installed",
          definition_origin: "mcp",
          title: "Alibaba MCP",
          description: "MCP tools",
          lock_state: "ok",
          problem: null,
          shadowed_builtin: false,
          verify: null,
          mcp: { server: "aliyun_mcp", fetched_at: "2026-11-24T00:00:00+00:00", stale: false },
          operations: [
            {
              key: "search",
              title: "Search",
              description: "Search",
              input_schema: { type: "object" },
              output_schema: {},
              effects: [],
              tags: [],
              resources: {},
              permissions: {},
              expose: true,
              execution: {
                mode: "request",
                timeout_ms: 30000,
                cancellation: "cooperative",
                on_revoke: "drain",
                retry: "never",
              },
              mcp: { server: "aliyun_mcp", tool: "search" },
              entry: null,
            },
          ],
          skills: [],
        });
      }),
    );
    const wrapper = mount(ConnectionsConfigPage);
    await flushPromises();
    await wrapper
      .findAll("[role=tab]")
      .find((tab) => tab.text() === "MCP")!
      .trigger("click");
    await flushPromises();
    await wrapper
      .findAll("[role=tab]")
      .find((tab) => tab.text() === "MCP servers")!
      .trigger("click");
    await flushPromises();
    await flushPromises();
    const table = wrapper.get("[data-testid=connection-list]");
    expect(table.text()).toContain("Alibaba Cloud");
    expect(table.text()).toContain("Secret stored");
    expect(table.text()).toContain("mcp.aliyun_mcp");
    await wrapper.get("[data-testid=connection-list] tbody button").trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("1 members");
    expect(wrapper.text()).toContain("search");
    await wrapper.get('input[type="search"]').setValue("missing");
    await flushPromises();
    expect(wrapper.text()).toContain("Nothing here yet.");
    wrapper.unmount();
  });
});
