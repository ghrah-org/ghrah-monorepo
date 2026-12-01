export default {
  props: ["scope"],
  render() {
    if (this.scope) return this.scope.project ? `选中项目：${this.scope.project.name}` : "未选中项目";
    return "测试 Provider 已连接";
  },
};
