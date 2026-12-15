import type { AbilityChoice } from "./template-client.ts";
import { memberKey } from "./template-client.ts";

export type AssemblyMemberRequest = {
  package: string;
  version: string;
  member: string;
  type: AbilityChoice["kind"];
  axes: { visible: boolean; bind: boolean };
  binding?: string;
};

export type AssemblyCreateRequest = {
  name: string;
  description: string;
  members: AssemblyMemberRequest[];
};

export function defaultsToBinding(item: AbilityChoice) {
  return item.kind === "operation" && item.declarable && item.bindable;
}

export function assemblyMember(
  item: AbilityChoice,
  aliases: ReadonlyMap<string, string>,
): AssemblyMemberRequest {
  const bind = defaultsToBinding(item);
  const binding = aliases.get(memberKey(item)) ?? item.member;
  return {
    package: item.package,
    version: item.version,
    member: item.member,
    type: item.kind,
    axes: { visible: true, bind },
    ...(bind ? { binding } : {}),
  };
}

export function assemblyRequest(
  name: string,
  description: string,
  catalog: readonly AbilityChoice[],
  chosen: ReadonlySet<string>,
  aliases: ReadonlyMap<string, string>,
): AssemblyCreateRequest {
  return {
    name,
    description,
    members: catalog.filter((item) => chosen.has(memberKey(item))).map((item) => assemblyMember(item, aliases)),
  };
}
