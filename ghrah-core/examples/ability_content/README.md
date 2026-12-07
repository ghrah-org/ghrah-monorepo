---
title: Ability 内容包示例
description: 单 Skill 内容包和本地获授内容测试所使用的文件
created: 2026-10-30
---

# Ability 内容包示例

`reporting/` 是一个 v1 内容包。它声明一个 Skill、文本与二进制附件和一个委托脚本。附件归属由 `ability.yaml` 的索引决定。

Core 提交内容快照后，通过项目内的实例选择和 Agent 授权提供 Skill 正文与附件。可以用 [本地内容测试](../../tests/ability/test_local_content.py) 查看读取流程，用 [内容容器测试](../../tests/ability/test_content_container.py) 查看授权、读取边界和快照恢复。
