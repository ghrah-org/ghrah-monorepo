// SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
//
// SPDX-License-Identifier: Apache-2.0

/**
 * Observer 动态构件入口：导出能力坞图标与自持页面。
 * Vue 运行时由宿主 `/shell/vue.js` 提供，页面只通过 `host.request` 访问数据。
 */
export { EvolutionIcon } from "./icons.ts";
export { EvolutionView } from "./view.ts";
