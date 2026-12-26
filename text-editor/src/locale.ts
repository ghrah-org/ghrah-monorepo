const zh = {
  filesUnavailable: "当前宿主未提供本地文件能力。",
  quote: "引用选区到草稿",
  text: "本地文本", textHint: "打开 UTF-8 文件，或从这里开始写作。",
  openFile: "打开文件", save: "保存", saveAs: "另存为", download: "下载副本", untitled: "未命名",
  discardText: "当前文档尚未保存。放弃更改并打开其他文件？", modified: "未保存", saved: "已保存",
  downloading: "已请求下载副本，原文件未改动。", reading: "正在打开…", writing: "正在保存…",
  fileChanged: "原文件已在外部更改或删除，请另存为。", fileInvalid: "仅支持 UTF-8 文本文件。",
  fileLarge: "文件超过 8 MiB。", openFailed: "无法打开文件，请检查读取权限。",
  saveFailed: "保存失败，内容已保留。请检查写入权限或另存为。",
  inserted: "已追加到草稿", rejected: "当前草稿无法接收选区",
};
const en: typeof zh = {
  filesUnavailable: "Local file access is unavailable in this host.",
  quote: "Quote selection in draft",
  text: "Local text", textHint: "Open a UTF-8 file or start writing here.",
  openFile: "Open file", save: "Save", saveAs: "Save as", download: "Download copy", untitled: "Untitled",
  discardText: "Discard unsaved changes and open another file?", modified: "Unsaved", saved: "Saved",
  downloading: "Download requested. The original file is unchanged.", reading: "Opening…", writing: "Saving…",
  fileChanged: "The file changed or was deleted. Use Save as.", fileInvalid: "Only UTF-8 text files are supported.",
  fileLarge: "File exceeds 8 MiB.", openFailed: "Cannot open file. Check read access.",
  saveFailed: "Save failed. Your edits are intact. Check write access or use Save as.",
  inserted: "Added to draft", rejected: "The draft cannot accept this selection",
};
export const t = new URLSearchParams(globalThis.location?.search).get("lang") === "en" ? en : zh;
