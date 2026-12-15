/** 桌面文案由宿主选择，业务构件仍使用自己的语言资源。 */
export const zh = {
  desktop: "桌面", settings: "桌面设置", shortcuts: "桌面快捷方式", launcher: "程序启动器",
  search: "搜索应用", noMatch: "没有匹配的应用", tray: "应用程序托盘",
  running: "运行中的应用", empty: "暂无运行中的应用", background: "后台运行",
  minimized: "已最小化", opened: "窗口已打开", connected: "已连接", offline: "未连接",
  pin: "固定到 Dock ", unpin: "从 Dock 取消固定 ", exit: "退出 ",
  wallpaper: "桌面背景", dawn: "晨雾", sunset: "暮霞", night: "月夜",
  compact: "紧凑 Dock", showShortcuts: "显示桌面快捷方式", local: "仅在当前桌面生效",
  minimize: "最小化", maximize: "最大化", restore: "还原", closeWindow: "关闭窗口",
  keep: "关闭窗口，保留应用", loading: "正在加载…", retry: "重试",
  loadFailed: (name: string) => "无法加载 " + name + "，请检查连接后重试。",
  confirmExit: (name: string) => "退出「" + name + "」？本桌面的未保存内容会丢失，共享服务将继续运行。",
  restart: "将新建桌面，当前视图及未保存的内容会丢失。继续吗？",
  connecting: "正在连接…", invalid: "桌面数据无效，请复制未保存的内容后新建桌面。",
  disconnected: "连接已断开，请先复制未保存的内容。", newDesktop: "新建桌面", dismiss: "知道了",
  launch: "启动应用", show: "显示窗口", close: "关闭窗口",
  STALE_REVISION: "桌面已变化，请核对后重试。",
  STALE_TARGET: "目标已失效，请重新选择应用或窗口。",
  ALREADY_VISIBLE: "窗口已经打开，请从 Dock 切换。",
  INVALID_COMMAND: "请求格式不受支持，请检查桌面与服务版本。",
  INTERRUPTED: "连接中断，操作结果未确认。请先复制未保存的内容。",
};

export const en: typeof zh = {
  desktop: "Desktop", settings: "Desktop settings", shortcuts: "Desktop shortcuts", launcher: "Launcher",
  search: "Search apps", noMatch: "No matching apps", tray: "Application tray",
  running: "Running apps", empty: "No apps running", background: "In background",
  minimized: "Minimized", opened: "Window open", connected: "Connected", offline: "Offline",
  pin: "Pin to Dock ", unpin: "Unpin from Dock ", exit: "Exit ",
  wallpaper: "Wallpaper", dawn: "Dawn", sunset: "Sunset", night: "Moonlight",
  compact: "Compact Dock", showShortcuts: "Show desktop shortcuts", local: "Applies to this desktop only",
  minimize: "Minimize", maximize: "Maximize", restore: "Restore", closeWindow: "Close window",
  keep: "Close window and keep app running", loading: "Loading…", retry: "Retry",
  loadFailed: name => "Could not load " + name + ". Check the connection and retry.",
  confirmExit: name => "Exit " + name + "? Unsaved work on this desktop will be lost. Shared services will keep running.",
  restart: "Start a new desktop? Current views and unsaved work will be lost.",
  connecting: "Connecting…", invalid: "Desktop data is invalid. Copy unsaved work before starting a new desktop.",
  disconnected: "Disconnected. Copy unsaved work first.", newDesktop: "New desktop", dismiss: "Dismiss",
  launch: "Launch app", show: "Show window", close: "Close window",
  STALE_REVISION: "The desktop changed. Check it and try again.",
  STALE_TARGET: "The target expired. Select an app or window again.",
  ALREADY_VISIBLE: "The window is already open. Select it in the Dock.",
  INVALID_COMMAND: "Unsupported request format. Check the desktop and service versions.",
  INTERRUPTED: "Disconnected before confirmation. Copy unsaved work first.",
};

export const language = new URLSearchParams(globalThis.location?.search).get("lang") === "en" ? "en" : "zh-CN";
export const t = language === "en" ? en : zh;
