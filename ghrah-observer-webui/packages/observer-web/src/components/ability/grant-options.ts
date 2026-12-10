// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

import type {
  AbilityGrantView,
  AbilityPackageGroupVersionView,
  AbilityPackageGroupView,
} from "@ghrah/protocol";

type GrantOptionReason =
  | "notCommitted"
  | "noSelectedVersion"
  | "noMembers"
  | "aliasConflict"
  | "alreadyGranted"
  | "versionUnavailable";

export interface GrantOption {
  key: string;
  group: AbilityPackageGroupView;
  version: AbilityPackageGroupVersionView | undefined;
  alias: string | null;
  reason: GrantOptionReason | null;
}

function packageGroupKey(group: AbilityPackageGroupView): string {
  return (
    group.full_name ??
    group.versions
      .map(
        (version) => version.project?.digest ?? `${version.origin ?? ""}:${version.version ?? ""}`,
      )
      .join("|")
  );
}

export function grantOption(group: AbilityPackageGroupView, grants: readonly AbilityGrantView[]) {
  const version = group.versions.find((entry) => entry.project?.selected);
  const instanceId = version?.project?.instance_id;
  const alias = group.name ?? group.namespace;
  const occupied = grants.find((grant) => grant.alias === alias);
  let reason: GrantOptionReason | null = null;
  if (!group.versions.some((entry) => entry.project?.committed)) {
    reason = "notCommitted";
  } else if (!version?.project?.committed || !instanceId) {
    reason = "noSelectedVersion";
  } else if (occupied && occupied.instance_id !== instanceId) {
    reason = "aliasConflict";
  } else if (version.agent?.granted || grants.some((grant) => grant.instance_id === instanceId)) {
    reason = "alreadyGranted";
  } else if (!alias || !version.agent || version.problem) {
    reason = "versionUnavailable";
  } else if (version.grantable_operations.length === 0 && version.skills.length === 0) {
    reason = "noMembers";
  }
  return { key: packageGroupKey(group), group, version, alias, reason } satisfies GrantOption;
}
