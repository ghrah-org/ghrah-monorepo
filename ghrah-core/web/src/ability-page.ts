import type { ObserverHost, ObserverSettingsPageScope } from "@ghrah/observer-web/host";
import type { PropType, WatchSource } from "vue";
import { defineComponent, h, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from "vue";
import type { AbilityHost, Access, Agent, JsonObject, Member, PackageGroup, PackageVersion, ToolRef } from "./ability-client.ts";
import { abilityClient, memberKey } from "./ability-client.ts";
import Catalog from "./catalog.ts";
import ImportDialog from "./import-dialog.ts";
import { importStyles } from "./import-styles.ts";
import { versionKey } from "./package-list.ts";
import VersionDetail from "./version-detail.ts";
import { styles } from "./styles.ts";
import { catalogStyles } from "./catalog-styles.ts";
import { cardStyles } from "./card-styles.ts";
import { detailStyles } from "./detail-styles.ts";

function errorText(error: unknown): string {
  const code = error instanceof Error && "code" in error ? error.code : undefined;
  switch (code) {
    case "ABILITY_DENIED": return "请先授予该能力成员。";
    case "TOOL_UNAVAILABLE": return "当前宿主未装配该成员，或安装版本已发生变化。";
    case "TOOL_NAME_CONFLICT": return error instanceof Error ? error.message : "工具名称冲突。";
    case "INVALID_ARGUMENT": return "请核对能力成员和工具名称。";
    default: return "能力管理请求失败，请重试。";
  }
}

function submit(event: Event, onSubmit: (data: FormData) => void) {
  event.preventDefault();
  if (event.currentTarget instanceof HTMLFormElement) onSubmit(new FormData(event.currentTarget));
}

export default defineComponent({
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ObserverSettingsPageScope>, required: true },
  },
  setup(props) {
    const api = abilityClient(props.host);
    const importing = ref(false);
    const importLimit = ref(0);
    const importNotice = ref("");
    let importTrigger: HTMLButtonElement | undefined;
    const groups = shallowRef<PackageGroup[]>([]);
    const hosts = shallowRef<AbilityHost[]>([]);
    const installed = ref(false);
    const expandedGroups = ref(new Set<string>());
    const expandedVersions = ref(new Set<string>());
    const revision = ref(0);
    const definition = shallowRef<Member | null>(null);
    const agents = shallowRef<Agent[]>([]);
    const nextAgent = ref<string | null>(null);
    const member = shallowRef<ToolRef | null>(null);
    const selectedAgent = ref("");
    const access = shallowRef<Access | null>(null);
    const error = ref("");
    const busy = ref(false);
    const catalogLoading = ref(false);
    const agentLoading = ref(false);
    const lifetime = new AbortController();
    let accessRequest: AbortController | undefined;
    let memberRequest: AbortController | undefined;

    async function loadImportStatus() {
      const signal = lifetime.signal;
      try {
        const status = await api.call("catalog-import-status", {}, signal);
        if (!signal.aborted && status && typeof status === "object"
          && "enabled" in status && status.enabled === true
          && "max_bytes" in status && typeof status.max_bytes === "number") {
          importLimit.value = status.max_bytes;
        }
      } catch {
        // Catalogs mounted without the optional upload route still support management.
      }
    }

    function dismissImport() {
      importing.value = false;
      void nextTick(() => importTrigger?.focus());
    }

    function imported(result: unknown) {
      dismissImport();
      if (result && typeof result === "object" && "full_name" in result && "version" in result) {
        const state = "already_installed" in result && result.already_installed === true ? "已安装过" : "已安装";
        importNotice.value = state + " " + String(result.full_name) + " " + String(result.version);
      }
      void loadCatalog();
    }

    async function loadCatalog() {
      const signal = lifetime.signal;
      if (catalogLoading.value) return;
      catalogLoading.value = true;
      try {
        const snapshot = await api.catalog(signal);
        if (!signal.aborted) {
          const available = new Set(snapshot.groups.flatMap((group) => group.versions
            .map((version) => versionKey(group.full_name, version.version))));
          expandedVersions.value = new Set([...expandedVersions.value].filter((key) => available.has(key)));
          const old = groups.value;
          expandedGroups.value = new Set(snapshot.groups.filter((group) =>
            expandedGroups.value.has(group.full_name)
            || (old.find((item) => item.full_name === group.full_name)?.versions.length === 1
              && group.versions.some((version) => expandedVersions.value.has(versionKey(group.full_name, version.version)))),
          ).map((group) => group.full_name));
          groups.value = snapshot.groups;
          hosts.value = snapshot.hosts;
          installed.value = snapshot.installed;
          revision.value += 1;
          const current = member.value;
          const version = current && groups.value.find((group) => group.full_name === current.package)
            ?.versions.find((item) => item.version === current.version);
          if (!version || !current || ![...version.operations, ...version.skills].includes(current.member)) {
            member.value = null;
          } else {
            void loadMember();
          }
        }
      } catch (failure) {
        if (!signal.aborted) error.value = errorText(failure);
      } finally {
        if (!signal.aborted) catalogLoading.value = false;
      }
    }

    async function loadMember() {
      memberRequest?.abort();
      definition.value = null;
      if (!member.value) return;
      const controller = new AbortController();
      memberRequest = controller;
      try {
        const data = await api.member(member.value, controller.signal);
        if (!controller.signal.aborted) definition.value = data;
      } catch (failure) {
        if (!controller.signal.aborted) error.value = errorText(failure);
      }
    }

    async function loadAgents(append = false) {
      const signal = lifetime.signal;
      if (agentLoading.value) return;
      agentLoading.value = true;
      try {
        const page = await api.agents(append ? nextAgent.value : null, signal);
        if (!signal.aborted) {
          agents.value = append ? [...agents.value, ...page.items] : page.items;
          nextAgent.value = page.next;
          if (!agents.value.some((item) => item.agent_id === selectedAgent.value)) {
            selectedAgent.value = agents.value[0]?.agent_id ?? "";
          }
        }
      } catch (failure) {
        if (!signal.aborted) error.value = errorText(failure);
      } finally {
        if (!signal.aborted) agentLoading.value = false;
      }
    }

    async function readAccess() {
      accessRequest?.abort();
      access.value = null;
      if (!member.value || !definition.value?.registered || !selectedAgent.value) return;
      const request = new AbortController();
      accessRequest = request;
      try {
        const data = await api.inspect(selectedAgent.value, member.value, request.signal);
        if (!request.signal.aborted) access.value = data;
      } catch (failure) {
        if (!request.signal.aborted) error.value = errorText(failure);
      }
    }

    const selection: WatchSource<unknown>[] = [selectedAgent, definition];
    watch(selection, () => { void readAccess(); });
    watch(member, () => { void loadMember(); });
    watch([busy, importing], ([writing, upload]) => {
      props.scope.setPending(writing || upload);
    }, { flush: "sync" });
    onMounted(() => {
      void Promise.all([loadCatalog(), loadAgents(), loadImportStatus()]).then(() => readAccess());
    });
    onBeforeUnmount(() => {
      props.scope.setPending(false);
      lifetime.abort();
      accessRequest?.abort();
      memberRequest?.abort();
    });

    async function run(action: string, body: JsonObject, refresh: () => Promise<void>) {
      if (busy.value) return;
      const signal = lifetime.signal;
      busy.value = true;
      error.value = "";
      try {
        await api.call(action, body, signal);
        if (!signal.aborted) await refresh();
      } catch (failure) {
        if (!signal.aborted) error.value = errorText(failure);
      } finally {
        if (!signal.aborted) busy.value = false;
      }
    }

    function toggle(set: Set<string>, key: string) {
      if (set.has(key)) set.delete(key);
      else set.add(key);
    }

    function fact(title: string, value: unknown) {
      if (value === undefined) return null;
      return h("details", { class: "ability-op" }, [
        h("summary", title), h("pre", { class: "ability-definition" }, JSON.stringify(value, null, 2)),
      ]);
    }

    function renderMember(ref: ToolRef, item: Member) {
      const key = memberKey(ref);
      const selected = access.value;
      const body = { agent_id: selectedAgent.value, ref: { ...ref } };
      return h("section", { class: "ability-panel", "aria-label": "能力成员详情" }, [
        h("header", [
          h("h2", ref.member),
          h("p", { class: "ability-meta" }, `${ref.package} · ${ref.version} · ${item.type}`),
        ]),
        typeof item.data.description === "string" && h("p", item.data.description),
        h("p", { class: "ability-meta" }, item.conversation ? "需显式授权，且模型须支持纯文本回复"
          : item.declarable && !item.managedExecutorRegistered ? "可配置默认工具，执行器当前离线"
          : item.executable ? "已装配执行器" : item.available ? "可授予技能内容" : "当前宿主未装配此成员"),
        item.type === "skill" ? [
          typeof item.data.path === "string" && h("p", [h("span", "正文 "), h("code", item.data.path)]),
          fact("素材", item.data.assets), fact("参考文档", item.data.references), fact("脚本", item.data.scripts),
        ] : [
          fact("输入参数", item.data.input_schema), fact("返回结果", item.data.output_schema),
          fact("效果", item.data.effects), fact("执行约束", item.data.execution),
          fact("权限", item.data.permissions), fact("MCP 来源", item.data.mcp),
        ],
        item.registered && h("label", [
          "Agent",
          h("select", {
            value: selectedAgent.value,
            onChange: (event: Event) => {
              if (event.currentTarget instanceof HTMLSelectElement) selectedAgent.value = event.currentTarget.value;
            },
          }, [
            h("option", { value: "" }, agents.value.length ? "选择 Agent" : "暂无 Agent"),
            ...agents.value.map((agent) => h("option", { value: agent.agent_id }, agent.name)),
          ]),
        ]),
        item.registered && nextAgent.value && h("button", {
          type: "button", disabled: agentLoading.value, onClick: () => loadAgents(true),
        }, "加载更多 Agent"),
        selected && h("div", { class: "ability-access", key: `${body.agent_id}:${key}` }, [
          h("p", { role: "status" }, selected.allowed ? "已授权" : "未授权"),
          h("button", {
            type: "button", disabled: busy.value || (!selected.allowed && !selected.grantable),
            onClick: () => run(selected.allowed ? "ability-revoke" : "ability-grant", body, readAccess),
          }, selected.allowed ? "撤销授权" : "授予能力"),
          !selected.grantable && h("p", { class: "ability-meta" }, "当前 Agent 的执行条件未满足"),
          selected.allowed && selected.bindable && h("form", { onSubmit: (event: Event) => submit(event, (data) => {
            void run("ability-bind", { ...body, name: String(data.get("name") ?? "") }, readAccess);
          }) }, [
            h("label", ["工具名称", h("input", { name: "name", required: true, value: ref.member })]),
            h("button", { type: "submit", disabled: busy.value }, "绑定工具"),
          ]),
          h("ul", selected.bindings.map((name) => h("li", { key: name }, [
            h("code", name),
            h("button", {
              type: "button", disabled: busy.value,
              onClick: () => run("ability-unbind", { agent_id: body.agent_id, name }, readAccess),
            }, "解除绑定"),
          ]))),
        ]),
      ]);
    }

    return () => h("section", { class: "core-ability-page", "aria-label": "能力管理" }, [
      h("style", styles + catalogStyles + cardStyles + detailStyles + importStyles),
      h("div", { class: "ability-workspace", inert: importing.value }, [
        error.value && h("p", { role: "alert", class: "ability-error" }, error.value),
        importNotice.value && h("p", { role: "status", class: "ability-import-notice" }, importNotice.value),
        h(Catalog, {
          groups: groups.value, hosts: hosts.value, installed: installed.value,
          configure: (host: AbilityHost, enabled: boolean, target: { package: string; version: string } | null) =>
            run("ability-host-configure", {
              principal: host.principal, contract: host.contract!, enabled, effects_for: target,
            }, loadCatalog),
          refreshing: busy.value || catalogLoading.value, pending: catalogLoading.value,
          refresh: () => run("catalog-reload", {}, loadCatalog),
          importPackage: importLimit.value > 0 ? (event: MouseEvent) => {
            if (event.currentTarget instanceof HTMLButtonElement) importTrigger = event.currentTarget;
            importing.value = true;
            importNotice.value = "";
          } : undefined,
          state: {
            groups: expandedGroups.value, versions: expandedVersions.value,
            toggleGroup: (group: string) => toggle(expandedGroups.value, group),
            toggleVersion: (group: string, version: string) => toggle(expandedVersions.value, versionKey(group, version)),
            detail: (group: string, version: PackageVersion) => h(VersionDetail, {
              key: versionKey(group, version.version), group, version,
              load: api.profile, revision: revision.value,
              select: (ref: ToolRef) => { member.value = ref; },
            }, {
              member: ({ keys }: { keys: readonly string[] }) => member.value?.package === group
                && member.value.version === version.version && keys.includes(member.value.member)
                && definition.value && renderMember(member.value, definition.value),
            }),
          },
        }),
      ]),
      importing.value && h(ImportDialog, {
        host: props.host, limit: importLimit.value, onClose: dismissImport, onInstalled: imported,
      }),
    ]);
  },
});
