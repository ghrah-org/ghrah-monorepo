// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * Observer 动态构件入口：导出能力坞图标与自持页面。
 * Vue 运行时由宿主 `/shell/vue.js` 提供，页面只通过 `host.request` 访问数据。
 */
export { EvolutionIcon } from "./icons.ts";
import { defineComponent, h, type PropType } from "vue";
import type { EvolutionViewHost } from "./api.ts";
import { EvolutionView as StandaloneEvolutionView } from "./view.ts";

/** Observer 能力坞中的嵌入视图：使用嵌入顶栏，不暴露独立页面的返回动作。 */
export const EvolutionView = defineComponent({
  name: "EmbeddedEvolutionView",
  props: {
    host: { type: Object as PropType<EvolutionViewHost>, required: true },
  },
  setup(props) {
    return () => h(StandaloneEvolutionView, { host: props.host, embedded: true });
  },
});
