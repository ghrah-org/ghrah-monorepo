import { defineComponent, h, nextTick, onScopeDispose, ref, shallowRef, useId, watch } from "vue";
import type { PropType } from "vue";
import type { PackageVersion, ToolRef, VersionProfile } from "./ability-client.ts";
import { issueLabel } from "./package-list.ts";

const tabs = { tools: "工具", skills: "Skill", mcp: "MCP" } as const;
const tabKeys = Object.keys(tabs) as (keyof typeof tabs)[];

function verification(profile: VersionProfile["verify"]) {
  return h("details", { open: true }, [
    h("summary", "版本校验"),
    profile ? h("div", { class: "ability-verify" }, [
      h("p", profile.ok ? "校验通过" : issueLabel(profile.code)),
      profile.expected && h("p", ["安装摘要 ", h("code", profile.expected)]),
      profile.actual && h("p", ["当前摘要 ", h("code", profile.actual)]),
      ...([["新增", profile.added], ["移除", profile.removed], ["变更", profile.changed]] as const)
        .filter(([, files]) => files.length).map(([label, files]) =>
          h("div", [h("p", label), h("ul", files.map((file) => h("li", { key: file }, file)))])),
      profile.truncated && h("p", "文件差异已截断"),
    ]) : h("p", { class: "ability-detail-note" }, "暂无校验结果"),
  ]);
}

export default defineComponent({
  props: {
    group: { type: String, required: true },
    version: { type: Object as PropType<PackageVersion>, required: true },
    revision: { type: Number, required: true },
    load: {
      type: Function as PropType<(group: string, version: string, signal: AbortSignal) => Promise<VersionProfile>>,
      required: true,
    },
    select: { type: Function as PropType<(ref: ToolRef) => void>, required: true },
  },
  setup(props, { slots }) {
    const tab = ref<keyof typeof tabs>("tools");
    const id = useId();
    const profile = shallowRef<VersionProfile | null>(null);
    const failed = ref(false);
    let request: AbortController | undefined;
    async function load() {
      request?.abort();
      const controller = new AbortController();
      request = controller;
      failed.value = false;
      try {
        const data = await props.load(props.group, props.version.version, controller.signal);
        if (!controller.signal.aborted) profile.value = data;
      } catch {
        if (!controller.signal.aborted) failed.value = true;
      }
    }
    watch(() => props.revision, load, { immediate: true });
    onScopeDispose(() => request?.abort());

    function steerTab(event: KeyboardEvent, key: keyof typeof tabs) {
      const start = tabKeys.indexOf(key);
      const target = {
        ArrowRight: (start + 1) % tabKeys.length,
        ArrowLeft: (start + tabKeys.length - 1) % tabKeys.length,
        Home: 0, End: tabKeys.length - 1,
      }[event.key];
      const next = target === undefined ? undefined : tabKeys[target];
      if (next === undefined) return;
      event.preventDefault();
      tab.value = next;
      void nextTick(() => document.getElementById(id + "-" + next)?.focus());
    }

    return () => {
      const { version, group } = props;
      const mcp = profile.value?.mcp;
      const members = tab.value === "tools" ? version.operations : version.skills;
      return h("section", { class: "ability-detail", "aria-label": "版本详情" }, [
        h("div", { class: "ability-member-tabs", role: "tablist", "aria-label": "能力成员" },
          tabKeys.map((name) => h("button", {
            type: "button", role: "tab", class: "ability-member-tab",
            id: id + "-" + name, "aria-controls": id + "-panel",
            "aria-selected": tab.value === name, tabindex: tab.value === name ? 0 : -1,
            onClick: () => { tab.value = name; },
            onKeydown: (event: KeyboardEvent) => steerTab(event, name),
          }, [
            tabs[name], name !== "mcp" && h("span", { class: "ability-member-tab-count" },
              name === "tools" ? version.operations.length : version.skills.length),
          ]))),
        failed.value && h("div", { class: "ability-detail-alert", role: "alert" }, [
          "读取版本详情失败", h("button", { type: "button", onClick: load }, "重试"),
        ]),
        !profile.value && !failed.value && h("p", { class: "ability-detail-note" }, "载入版本详情…"),
        h("div", { role: "tabpanel", id: id + "-panel", "aria-labelledby": id + "-" + tab.value }, tab.value === "mcp"
          ? [mcp ? h("dl", { class: "ability-op-facts ability-op-facts-solo" }, [
            h("dt", "服务器"), h("dd", mcp.server), mcp.fetched && h("dt", "采集时间"),
            mcp.fetched && h("dd", mcp.fetched), h("dt", "快照"),
            h("dd", mcp.failed ? "读取失败" : mcp.stale ? "过期" : "已记录"),
          ]) : h("p", { class: "ability-detail-note" }, "此版本没有 MCP 快照")]
          : [h("div", { class: "ability-ops" }, members.map((member) => {
            const details = profile.value?.members.find((entry) => entry.key === member);
            return h("article", { class: "ability-op", key: member }, [
              h("header", { class: "ability-op-head" }, [
                h("button", {
                  type: "button", class: "ability-op-key",
                  onClick: () => props.select({ package: group, version: version.version, member }),
                }, member),
                details?.title && details.title !== member && h("h4", { class: "ability-op-title" }, details.title),
                h("span", { class: "ability-op-badges" }, [
                  details?.mcp && h("span", { class: "ability-chip ability-chip-mcp" }, "MCP"),
                  details?.conversation
                    ? h("span", { class: "ability-chip" }, "纯文本对话")
                    : details?.expose === false && h("span", { class: "ability-chip", "data-tone": "off" }, "内部成员"),
                ]),
              ]),
              details?.description && h("p", { class: "ability-op-desc" }, details.description),
            ]);
          })), !members.length && h("p", { class: "ability-detail-note" }, "此类成员为空")]),
        tab.value !== "mcp" && slots.member?.({ keys: members }),
        verification(profile.value?.verify ?? null),
      ]);
    };
  },
});
