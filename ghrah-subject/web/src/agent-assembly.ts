import type { AbilityChoice } from "./template-client.ts";
import { memberKey } from "./template-client.ts";

export type AssemblyMemberRequest = {
  package: string;
  version: string;
  member: string;
  type: AbilityChoice["kind"];
};

export type AssemblyCreateRequest = {
  name: string;
  description: string;
  members: AssemblyMemberRequest[];
};

export function assemblyMember(item: AbilityChoice): AssemblyMemberRequest {
  return { package: item.package, version: item.version, member: item.member, type: item.kind };
}

export function assemblyRequest(
  name: string,
  description: string,
  catalog: readonly AbilityChoice[],
  chosen: ReadonlySet<string>,
): AssemblyCreateRequest {
  return {
    name,
    description,
    members: catalog.filter((item) => chosen.has(memberKey(item))).map(assemblyMember),
  };
}
