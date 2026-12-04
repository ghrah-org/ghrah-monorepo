# fix(subject): 零补丁成员不再生成候选版本

## Summary

这是自进化流水线的候选聚合修复。P10 即使 `patch_changes=0` 也会把成员的基础文件快照写到 `patch/files`；原来的聚合只看文件是否存在，于是把“没有修改”误判为“有修改”，生成并自动安装一个 no-op 候选版本。

```diff
 _member_changes
   for member:
     if patch/files does not exist:
       continue
+    if patch/changes.json.patch_changes == 0:
+      continue
     collect files
```

修复后，零补丁成员不会进入候选聚合；没有实际修改时任务以 `no_patch` 结束，不再产生新版本。

## Evidence

### Before

独立算法项目基于九夏数据第一次试跑：

```text
ability:  cutting_tool.cutter-agent 0.4.1
P10:      4 个成员全部 proposed=0 applied=0
result:   status=done
version:  0.4.1 → 0.4.2
adopted:  true
```

候选版本实际只是基础文件快照，没有真实修改。

### After

修复后重新跑同一批数据：

```text
task_id: standalone-20261204004018
status:  no_patch / rejected
changes: 0
version: candidate_version="", adopted=false
```

新增回归测试：

```text
test_zero_patch_member_is_not_aggregated
  → aggregate_task 返回 status=no_patch
  → candidate/ 不存在
  → task.status=rejected
```

测试与门禁：

```text
uv run pytest ghrah-subject/tests/evolution -q
→ 100 passed

uv run pytest ghrah-subject -q
→ 1043 passed, 23 skipped
```

## Merge Danger

**Door:** two-way

只改 `aggregate_task` 的候选收集条件，并新增一条测试；revert 即可恢复旧行为，不涉及数据迁移。

**Blast Radius:** narrow

- 影响范围限于“没有实际补丁但存在基础文件快照”的任务。
- 正常有补丁的任务行为不变。
- 自动落版本路径仍然保留：真实补丁、验证通过时继续自动安装新版本。
- 修复后，零补丁任务从“生成 no-op 版本”变为“明确 `no_patch`”，这是预期的行为变化。
- 该修复来自独立算法项目 `D:\codeWorkSpace\evolution-standalone` 的实际运行发现；独立项目本身不在本提交/PR 的 diff 内。