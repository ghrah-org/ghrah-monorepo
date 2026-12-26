# SPDX-License-Identifier: Apache-2.0
"""用已验收批次复核缺证据、混代与业务回执不符时的拒绝行为。"""

import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    not (os.getenv("GHRAH_TRIAL_BATCH") and os.getenv("GHRAH_TRIAL_EVIDENCE")),
    reason="需要已核验的双端发行批次和独立的试用证据目录",
)


@pytest.mark.parametrize(
    ("file", "fields", "replacement", "reason"),
    [
        ("direct/rust.json", ("generation",), "other", "rust"),
        ("consumers/rust.json", ("node", "old_result"), "OK", "node"),
        ("consumers/python-threaded.json", ("go", "denied_action"), "OK", "拒权"),
        ("consumers/python.json", ("calls", "go-to-node", "principal"), "fake", "go-to-node"),
        (
            "release/rust/kernel-only/ready.json",
            ("init", "kernel", "sha256"),
            "wrong",
            "kernel-only",
        ),
        ("release/rust/ghrah/ready.json", ("init", "services"), {}, "ghrah"),
        ("release/python/ghrah/cleanup.json", ("temp_removed",), False, "临时安装域"),
        ("recovery/subject-project.json", ("readers",), [], "兼容组合"),
        ("recovery/subject-project.json", ("from",), "other", "换代方向"),
        ("recovery/subject-abilities.json", ("data_identity",), [], "数据根身份"),
        ("minimal/switch.json", (0, "branch_id"), "other", "branch_id"),
        ("browser/agent-room/switch.json", ("duplicate",), "other", "聊天去重"),
        ("browser/subject-project/switch.json", ("protected",), 200, "项目和工作区"),
        ("browser/subject-abilities/switch.json", ("effects",), [], "业务效果"),
        (
            "browser/ghrah/switch.json",
            ("launches", 1, "observer", "otherServicesStable"),
            False,
            "Observer 重连",
        ),
    ],
)
def test_reject_changed_receipt(
    monkeypatch: pytest.MonkeyPatch, file: str, fields: tuple, replacement: object, reason: str
) -> None:
    """只在内存中改动一条证据，要求按预期原因拒绝，保留原始回执。"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import audit_kernel_trial as trial

    batch = Path(os.environ["GHRAH_TRIAL_BATCH"])
    root = Path(os.environ["GHRAH_TRIAL_EVIDENCE"])
    read = trial._read

    def changed(path):
        receipt = read(path)
        if path == root / file:
            item = receipt
            if file.startswith("recovery/"):
                item = next(row for row in reversed(receipt) if "readers" in row)
            for key in fields[:-1]:
                item = item[key]
            item[fields[-1]] = replacement
        return receipt

    monkeypatch.setattr(trial, "_read", changed)
    with pytest.raises(ValueError, match=reason):
        if file.startswith(("consumers/", "direct/")):
            trial._consumers(batch, root, Path(file).parts[0])
        else:
            name = "core-minimal" if file.startswith("minimal/") else Path(file).stem
            if file.startswith(("release/", "browser/")):
                name = Path(file).parent.name
            plan = read(batch / "python/releases" / name / "runtime-plan.json")
            trial._profile(batch, root, name, plan["boot"])
