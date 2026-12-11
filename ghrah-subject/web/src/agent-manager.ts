import type { ObserverHost } from "@ghrah/observer-web/host";
import type { PropType } from "vue";
import { defineComponent, h } from "vue";
import { AgentPanel } from "./agent-panel.ts";
import type { ProjectSlotScope } from "./api.ts";
import { managementApi } from "./api.ts";

export default defineComponent({
  name: "AgentManager",
  props: {
    host: { type: Object as PropType<ObserverHost>, required: true },
    scope: { type: Object as PropType<ProjectSlotScope>, required: true },
  },
  setup(props) {
    const api = managementApi(props.host);
    return () => {
      const project = props.scope.project;
      return project?.agent_management ? h(AgentPanel, {
        key: project.project_id, host: props.host, api, projectId: project.project_id, projectName: project.name, archived: project.archived,
        workspaceAccess: project.agent_workspace, usageEnabled: project.agent_usage,
        branchReadEnabled: project.agent_branch_read, actionChainEnabled: project.agent_action_chain,
        contextWriteEnabled: project.agent_context_write, branchForkEnabled: project.agent_branch_fork,
        deleteEnabled: project.agent_delete,
        roomDefaultBranchWrite: project.room_default_branch_write,
        branchConfigurationEnabled: project.agent_branch_configuration,
        branchUpdateEnabled: project.agent_branch_update,
        branchCompactionEnabled: project.agent_branch_compaction_read,
        branchCompactionEditable: project.agent_branch_compaction_write,
        turnControlEnabled: project.agent_turn_control,
        executionWriteEnabled: project.agent_execution_write,
        abilityAccess: project.agent_abilities,
      }) : null;
    };
  },
});
