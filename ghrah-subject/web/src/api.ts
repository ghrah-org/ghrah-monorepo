import type { ObserverHost, ObserverJson } from "@ghrah/observer-web/host";
import type { AppearanceScope } from "./appearance.ts";
import type { RoomDirectory } from "./room-directory.ts";
import type { ProjectView } from "./project-navigation.ts";
import { templatesApi } from "./template-client.ts";

export type Arguments = Record<string, ObserverJson>;
export type RestartPolicy = "resume" | "pause" | "drop";

export interface Project {
  project_id: string;
  name: string;
  description: string;
  archived: boolean;
  revision: number;
  on_restart: RestartPolicy;
  agent_management?: boolean;
  agent_delete?: boolean;
  agent_usage?: boolean;
  agent_branch_read?: boolean;
  agent_action_chain?: boolean;
  agent_context_write?: boolean;
  agent_branch_fork?: boolean;
  agent_branch_configuration?: boolean;
  agent_branch_update?: boolean;
  agent_branch_compaction_read?: boolean;
  agent_branch_compaction_write?: boolean;
  agent_turn_control?: boolean;
  agent_execution_write?: boolean;
  agent_abilities?: "read" | "write";
  room_chat?: boolean;
  room_default_branch_write?: boolean;
  room_history_archive?: boolean;
  agent_workspace?: "read" | "write";
}

export interface AgentRuntimeSummary {
  phase: string;
  desired_state?: "running" | "stopped";
  recovery?: "pause" | "drop" | null;
}

export interface ProjectAgent {
  project_id: string;
  agent_id: string;
  template_revision: number;
  template_id?: string;
  name: string;
  description: string;
  archived: boolean;
  revision: number;
  runtime?: AgentRuntimeSummary;
  deletion_state?: "deleting" | "deleted";
}

export interface AgentFilters {
  query: string;
  archive_state: "active" | "archived" | "all";
  phase: string | null;
}

/** Project 根构件交给直属 Observer NodeTree 子构件的选中项。 */
export interface ProjectSlotScope {
  readonly project: Readonly<Project> | null;
}

export interface ProjectNavigationScope extends ProjectSlotScope {
  readonly view: ProjectView | null;
  readonly rooms: RoomDirectory;
  readonly activeRoomId: string | null;
  openRoom(room: Room): void;
  manageRoom(room: Room): void;
  archiveRoom(room: Room): void;
  createRoom(name: string, done: () => void): void;
  readonly creatingRoom: boolean;
  readonly creationError: string;
  readonly profileTarget: HTMLElement | null;
  readonly settingsTarget: HTMLElement | null;
  readonly appearance: AppearanceScope;
  selectView(view: ProjectView): void;
}

export interface Room {
  room_id: string;
  project_id: string;
  name: string;
  archived: boolean;
  revision: number;
  member_summary?: RoomMemberSummary;
}

interface RoomMemberSummary {
  count: number;
  preview: { agent_id: string; name: string }[];
}

interface RoomMember {
  agent_id: string;
  name: string;
  archived: boolean;
}

export interface Workspace {
  workspace_id: string;
  project_id: string;
  name: string;
  path: string;
  is_default: boolean;
  read_only: boolean;
  direct_create: boolean;
  available: boolean;
}

export interface WorkspaceLocation {
  workspace_id: string;
  subpath: string;
}

export interface AgentWorkspaceStatus {
  current: string | null;
  next_start: string | null;
  problem: { message: string } | null;
}

export interface AgentWorkspaceConfig extends AgentWorkspaceStatus {
  revision: number;
  override: WorkspaceLocation | null;
  read_roots: string[];
  write_roots: string[];
}

export interface Page<T> {
  items: T[];
  next: string | null;
  revision: number | null;
}

function record(value: unknown): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new TypeError("管理数据格式无效");
  }
  return value as Record<string, unknown>;
}

function string(value: unknown): string {
  if (typeof value !== "string") throw new TypeError("管理数据的文本字段无效");
  return value;
}

function boolean(value: unknown): boolean {
  if (typeof value !== "boolean") throw new TypeError("管理数据的状态字段无效");
  return value;
}

function revision(value: unknown): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) {
    throw new TypeError("管理数据的修订无效");
  }
  return value;
}

export function project(value: unknown): Project {
  const row = record(value);
  return {
    project_id: string(row.project_id), name: string(row.name), description: string(row.description),
    archived: boolean(row.archived), revision: revision(row.revision),
    on_restart: row.on_restart === "pause" || row.on_restart === "drop" ? row.on_restart : "resume",
    agent_management: row.agent_management === true,
    agent_usage: row.agent_usage === true,
    agent_branch_read: row.agent_branch_read === true,
    agent_delete: row.agent_delete === true,
    agent_action_chain: row.agent_action_chain === true,
    agent_context_write: row.agent_context_write === true,
    agent_branch_fork: row.agent_branch_fork === true,
    agent_branch_configuration: row.agent_branch_configuration === true,
    agent_branch_update: row.agent_branch_update === true,
    agent_branch_compaction_read: row.agent_branch_compaction_read === true,
    agent_branch_compaction_write: row.agent_branch_compaction_write === true,
    agent_turn_control: row.agent_turn_control === true,
    agent_execution_write: row.agent_execution_write === true,
    agent_abilities: row.agent_abilities === "read" || row.agent_abilities === "write" ? row.agent_abilities : undefined,
    room_chat: row.room_chat === true,
    room_default_branch_write: row.room_default_branch_write === true,
    room_history_archive: row.room_history_archive === true,
    agent_workspace: row.agent_workspace === "read" || row.agent_workspace === "write" ? row.agent_workspace : undefined,
  };
}

function agent(value: unknown): ProjectAgent {
  const row = record(value);
  return {
    project_id: string(row.project_id), agent_id: string(row.agent_id),
    template_revision: revision(row.template_revision), ...(typeof row.template_id === "string" ? { template_id: row.template_id } : {}), name: string(row.name),
    description: string(row.description), revision: revision(row.revision),
    archived: boolean(row.archived),
    ...(row.runtime === undefined ? {} : { runtime: { phase: string(record(row.runtime).phase) } }),
  };
}

/** 只接受指向本次项目和精确模板修订的稳定关系。 */
export function createdAgent(value: unknown, input: Arguments): ProjectAgent {
  const item = agent(value);
  const id = /^[0-9a-f]{32}$/;
  if (!id.test(item.agent_id) || !id.test(item.project_id) || item.project_id !== input.project_id ||
      !item.template_id || !id.test(item.template_id) || item.template_id !== input.template_id ||
      item.template_revision < 1 || item.template_revision !== input.template_revision) {
    throw new TypeError("创建回执与请求不符");
  }
  const state = record(value).deletion_state;
  if (state === undefined) return item;
  if (state !== "deleting" && state !== "deleted") throw new TypeError("删除状态无效");
  return { ...item, deletion_state: state };
}

function memberSummary(value: unknown): RoomMemberSummary {
  const summary = record(value);
  if (!Array.isArray(summary.preview)) throw new TypeError("房间成员摘要无效");
  return {
    count: revision(summary.count),
    preview: summary.preview.map((value: unknown) => {
      const member = record(value);
      return { agent_id: string(member.agent_id), name: string(member.name) };
    }),
  };
}

export function room(value: unknown): Room {
  const row = record(value);
  return {
    room_id: string(row.room_id), project_id: string(row.project_id), name: string(row.name),
    archived: boolean(row.archived), revision: revision(row.revision),
    ...(row.member_summary === undefined ? {} : { member_summary: memberSummary(row.member_summary) }),
  };
}

function roomMember(value: unknown): RoomMember {
  const row = record(value);
  return { agent_id: string(row.agent_id), name: string(row.name), archived: boolean(row.archived) };
}

function workspace(value: unknown): Workspace {
  const row = record(value);
  return {
    workspace_id: string(row.workspace_id), project_id: string(row.project_id), name: string(row.name),
    read_only: row.read_only === undefined ? false : boolean(row.read_only),
    direct_create: row.direct_create === undefined ? false : boolean(row.direct_create),
    path: string(row.path), is_default: boolean(row.is_default), available: boolean(row.available),
  };
}

function workspaceConfig(value: unknown): AgentWorkspaceConfig {
  const data = record(value);
  const location = data.override === null ? null : record(data.override);
  if (!Array.isArray(data.read_roots) || !Array.isArray(data.write_roots)) {
    throw new TypeError("Agent 的路径授权格式无效");
  }
  return {
    revision: revision(data.revision),
    current: data.current === null ? null : string(data.current),
    next_start: data.next_start === null ? null : string(data.next_start),
    problem: data.problem === null ? null : { message: string(record(data.problem).message) },
    override: location && { workspace_id: string(location.workspace_id), subpath: string(location.subpath) },
    read_roots: data.read_roots.map(string),
    write_roots: data.write_roots.map(string),
  };
}

function page<T>(value: unknown, decode: (value: unknown) => T, revisioned = false): Page<T> {
  const data = record(value);
  if (!Array.isArray(data.items)) throw new TypeError("管理列表格式无效");
  return {
    items: data.items.map(decode), next: data.next_cursor === null ? null : string(data.next_cursor),
    revision: revisioned ? revision(data.revision) : null,
  };
}

export function managementApi(host: ObserverHost) {
  const call = (action: string, body: Arguments, signal?: AbortSignal) =>
    host.request(`/api/subject/project/${action}`, "POST", { body, signal });
  return {
    call,
    templateMemberOptions: (signal: AbortSignal) => templatesApi(host).memberOptions(signal),
    projects: async (cursor: string | null, signal: AbortSignal) =>
      page(await call("project-list", { cursor, include_archived: true }, signal), project),
    rooms: async (project_id: string, cursor: string | null, signal: AbortSignal) => {
      const result = page(await call("room-list", {
        project_id, cursor, include_archived: true, include_member_summary: true,
      }, signal), room);
      signal.throwIfAborted();
      if (result.items.some((item) => item.project_id !== project_id)) throw new TypeError("Room 项目不匹配");
      return result;
    },
    room: async (project_id: string, room_id: string, signal: AbortSignal) => {
      const result = room(await call("room-get", { project_id, room_id, include_member_summary: true }, signal));
      signal.throwIfAborted();
      if (result.project_id !== project_id || result.room_id !== room_id) throw new TypeError("Room 归属不匹配");
      return result;
    },
    roomMembers: async (project_id: string, room_id: string, cursor: string | null, signal: AbortSignal) =>
      page(await call("room-member-list", { project_id, room_id, cursor }, signal), roomMember),
    workspaces: async (project_id: string, cursor: string | null, signal: AbortSignal) =>
      page(await call("workspace-list", { project_id, cursor }, signal), workspace, true),
    agentWorkspace: async (project_id: string, agent_id: string, signal: AbortSignal) =>
      workspaceConfig(await call("workspace-agent-get", { project_id, agent_id }, signal)),
    agents: async (project_id: string, cursor: string | null, signal: AbortSignal, filters?: AgentFilters) =>
      page(await call("project-agent-list", {
        project_id, cursor, include_archived: true, include_runtime: true, ...filters,
      }, signal), agent),
  };
}

export type ManagementApi = ReturnType<typeof managementApi>;
