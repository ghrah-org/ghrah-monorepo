import { h } from "vue";
import type { AgentFilters, ProjectAgent } from "./api.ts";

const phases: Record<string, string> = {
  disabled: "已停止", ready: "运行中", failed: "启动或运行失败",
  starting: "启动中", stopping: "正在停止", unavailable: "状态未知",
};

export function agentPhaseLabel(phase?: string): string {
  return phase && Object.hasOwn(phases, phase) ? phases[phase]! : phases.unavailable!;
}

export function agentFilters(
  searchId: string, filters: AgentFilters, update: (filters: AgentFilters) => void,
) {
  return h("div", { class: "project-agent-filters" }, [
    h("label", ["搜索 Agent", h("input", {
      id: searchId, type: "search", value: filters.query, maxlength: 100,
      placeholder: "名称、ID 或说明",
      onInput: (event: Event) => {
        const input = event.currentTarget as HTMLInputElement;
        if (!(event instanceof InputEvent && event.isComposing)) update({ ...filters, query: input.value });
      },
      onCompositionend: (event: CompositionEvent) =>
        update({ ...filters, query: (event.currentTarget as HTMLInputElement).value }),
    })]),
    h("label", ["运行状态", h("select", {
      value: filters.phase ?? "",
      onChange: (event: Event) => update({ ...filters, phase: (event.currentTarget as HTMLSelectElement).value || null }),
    }, [h("option", { value: "" }, "全部运行状态"), ...Object.entries(phases).map(([value, label]) =>
      h("option", { value }, label))])]),
    h("label", ["归档状态", h("select", {
      value: filters.archive_state,
      onChange: (event: Event) => update({
        ...filters, archive_state: (event.currentTarget as HTMLSelectElement).value as AgentFilters["archive_state"],
      }),
    }, [
      h("option", { value: "active" }, "未归档"),
      h("option", { value: "archived" }, "已归档"),
      h("option", { value: "all" }, "全部 Agent"),
    ])]),
  ]);
}

export function agentCard(item: ProjectAgent, id: string, detailId: string, open: boolean, toggle: () => void) {
  return h("li", { key: item.agent_id, class: "project-agent-card" }, [
    h("button", {
      id, type: "button", "aria-expanded": open, "aria-controls": open ? detailId : undefined,
      "aria-label": item.name, "aria-describedby": `${id}-summary`, onClick: toggle,
    }, [
      h("span", { class: "project-agent-tile", "aria-hidden": "true" },
        Array.from(item.name).slice(0, 2).join("").toUpperCase()),
      h("span", { class: "project-agent-card-content" }, [
        h("strong", item.name),
        h("span", { id: `${id}-summary`, class: "project-agent-card-content" }, [
          h("span", { class: "project-agent-card-description", title: item.agent_id }, "ID " + item.agent_id),
          item.description && h("span", { class: "project-agent-card-description" }, item.description),
          h("span", { class: "project-agent-status" }, [
            h("span", { class: "project-status-chip" }, agentPhaseLabel(item.runtime?.phase)),
            item.archived && h("span", { class: "project-status-chip" }, "已归档"),
          ]),
        ]),
      ]),
      h("span", { class: "project-agent-chevron", "aria-hidden": "true" }, "⌄"),
    ]),
  ]);
}
