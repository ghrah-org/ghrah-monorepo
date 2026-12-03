// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

export {
  pendingDeliveryActivity,
  projectTurnActivity,
  type RoomActivity,
  type RoomActivityPhase,
} from "./room-activity.js";

export {
  createAbilityTreeClient,
  createRestAbilityTreeTransport,
  type AbilityTreeClient,
  type AbilityTreeTransport,
} from "./ability-tree.js";
export {
  abilityControlClient,
  setAbilityControlClientFactory,
  type AbilityControlClientFactory,
} from "./ability-client.js";
export {
  agentControlClient,
  createAgentControlClient,
  setAgentControlClientFactory,
  type AgentControlClient,
  type AgentControlClientFactory,
  type AgentControlClientOptions,
  type AgentDesiredState,
} from "./agent-control.js";
export {
  AbilityConflictError,
  createAbilityControlClient,
  type AbilityAdminQuery,
  type AbilityChangesQuery,
  type AbilityControlClient,
  type AbilityControlClientOptions,
  type AbilityMcpProbeOptions,
} from "./ability-control.js";
export {
  deriveHttpBase,
  HttpClient,
  HttpError,
  type HttpClientOptions,
  type HttpQuery,
  type HttpQueryValue,
  type HttpRequestOptions,
  type HttpUploadOptions,
} from "./http.js";
export {
  artifactContentUrl,
  artifactsClient,
  createArtifactsClient,
  listArtifacts,
  listWorkspaceFiles,
  publishArtifact,
  readArtifact,
  readWorkspaceFile,
  setArtifactsClientForTest,
  workspaceFileContentUrl,
  workspaceFileUrl,
  type ArtifactBytes,
  type ArtifactSourceView,
  type ArtifactsClient,
  type ArtifactsClientOptions,
  type ArtifactsFetch,
  type ArtifactsFetchInit,
  type ArtifactsFetchResponse,
  type ArtifactView,
  type PublishArtifactRequest,
  type WorkspaceEntryView,
  type WorkspaceListingView,
} from "./artifacts.js";
export {
  attachmentClient,
  attachmentPath,
  attachmentUrl,
  createAttachmentClient,
  DEFAULT_ATTACHMENT_TIMEOUT_MS,
  MAX_ATTACHMENT_BYTES,
  setAttachmentClientForTest,
  uploadAttachment,
  type AttachmentClient,
  type AttachmentClientOptions,
  type AttachmentUploadProgress,
  type UploadAttachmentOptions,
  type UploadBody,
  type UploadedAttachment,
  type UploadXhr,
  type UploadXhrProgressEvent,
} from "./attachments.js";
export { type ConnectStoresOptions, connectStores } from "./bind.js";
export {
  AgentTemplatesApi,
  createAgentTemplatesApi,
  type AgentTemplateListQuery,
} from "./agent-templates.js";
export { clearAgentDerived, clearProjectDerived, clearRoomDerived } from "./clear-derived.js";
export {
  type CreateProjectOptions,
  type ListProjectsOptions,
  ObserverClient,
  type ObserverRequestContext,
  type ProjectDeleteTarget,
  type ProjectLifecycleTarget,
  type RoomLifecycleTarget,
  type RoomSendOptions,
} from "./client.js";
export { RestProjectObserverClient } from "./client-project-rest.js";
export {
  createProjectControlClient,
  projectControlClient,
  projectErrorResult,
  type ProjectControlClient,
  type ProjectCreateOptionsLike,
  type ProjectDeleteQuery,
  type ProjectListQuery,
  toProjectCreatePayload,
} from "./project-control.js";
export {
  applyProjectListResult,
  applyProjectRemoved,
  applyProjectUpsert,
} from "./project-projection.js";
export {
  DEFAULT_PROJECT_API_MODE,
  type ProjectApiMode,
  resolveProjectApiMode,
} from "./project-api.js";
export {
  TurnApiClient,
  type RollbackPreviewOptions,
  type TranscriptPageOptions,
  type TurnListOptions,
  type TurnNodesPageOptions,
} from "./turn-api.js";
export {
  createTranscriptReader,
  type RoomHistoryPosition,
  type TranscriptReader,
} from "./transcript-reader.js";
export { humanStateOf, isAnchor, projectExchanges, type Exchange } from "./exchanges.js";
export {
  isActiveTurn,
  MAX_TURN_DETAILS,
  MAX_CACHED_TRANSCRIPTS,
  type TranscriptPageMode,
  type TranscriptRoom,
  type TurnTarget,
  useTranscriptStore,
} from "./stores/transcript.js";
export {
  createFrameBatcher,
  createSyncBatcher,
  type FrameBatcher,
  type ScheduleFn,
} from "./frame-batcher.js";
export {
  type ChatBlock,
  isVideoBlock,
  parseChatBlock,
  parseVideoBlock,
  textFromChatBlocks,
  type VideoBlockLike,
  type VideoFrameBlockLike,
} from "./block-compat.js";
export {
  type ChatEntry,
  type ChatEntryKind,
  contentBlocksFromData,
  type FileChange,
  type FileChangeScope,
  projectNodeToFileChanges,
  textFromBlocks,
  withTextContent,
} from "./projection.js";
export {
  type AgentKey,
  type AgentTarget,
  agentKey,
  branchKey,
  type ChainTarget,
  chainKey,
  hasCompleteAgentKey,
  hasCompleteChainTarget,
  type RoomTarget,
  roomKey,
  type SessionTarget,
  sameAgent,
  sessionKey,
} from "./scope.js";
export {
  type ActionChainProjection,
  type ProjectionDiagnostic,
  useActionChainsStore,
} from "./stores/action-chains.js";
export {
  abilityAdminKey,
  type AbilityAdminRecord,
  type AbilityFocus,
  grantOperationKeys,
  replacementGrant,
  useAbilityAdminStore,
} from "./stores/ability-admin.js";
export {
  abilityPackageVersionKey,
  type ProbeRecord,
  type VersionProfileRecord,
  useAbilityPackagesStore,
} from "./stores/ability-packages.js";
export { type AgentInfo, type AgentListItem, useAgentsStore } from "./stores/agents.js";
export { type BranchProjection, useBranchesStore } from "./stores/branches.js";
export { useChangesStore } from "./stores/changes.js";
export {
  DEFAULT_HUMAN_AUTHOR,
  type OptimisticChatEntry,
  type RoomSendAttempt,
  useChatStore,
} from "./stores/chat.js";
export { type ConnectionState, useConnectionStore } from "./stores/connection.js";
export {
  type ContextUsageDisplay,
  type ContextUsageEntry,
  type ContextUsageSnapshot,
  useContextUsageStore,
} from "./stores/context-usage.js";
export { type HitlRequest, useHitlStore } from "./stores/hitl.js";
export {
  type AbilityManifestInfo,
  type AgentManifestInfo,
  extractAbilityList,
  extractAgentList,
  extractManifestEntry,
  extractValidationResult,
  useManifestsStore,
  type ValidationResult,
} from "./stores/manifests.js";
export { useProjectsStore } from "./stores/projects.js";
export { usePluginsStore } from "./stores/plugins.js";
export { useRoomsStore } from "./stores/rooms.js";
export { type SessionProjection, useSessionsStore } from "./stores/sessions.js";
export { useTasksStore } from "./stores/tasks.js";
export { getVisibleNodes } from "./visible-nodes.js";

export { AgentEntity } from "./agent-entity.js";
