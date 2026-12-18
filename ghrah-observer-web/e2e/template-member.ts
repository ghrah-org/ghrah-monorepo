/** 将实例创建所选的精确操作映射为模板成员。 */
export function templateMember(ref: { package: string; version: string; member: string }) {
  const [namespace, name] = ref.package.split(".");
  return {
    namespace, name, version: ref.version, member: `${ref.package}.${ref.member}`,
    type: "operation", ability_type: "external",
  };
}
