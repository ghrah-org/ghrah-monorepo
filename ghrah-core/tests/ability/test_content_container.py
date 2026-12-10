# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0
"""真实快照、关系库和本地内容服务的消费闭环及失败边界。"""

import asyncio
import base64
import hashlib
import json
import os
import shutil
from dataclasses import replace
from pathlib import Path

import aiosqlite
import pytest
import yaml
from ghrah.protocol.ability_tree import (
    BindToolRequest,
    GrantAbilityRequest,
    RevokeAbilityRequest,
    SkillReadScope,
)

from ghrah.ability.access import AbilityAccessStore, AccessError, AccessIdentity
from ghrah.ability.content import CaptureLimits, ContentReadRequest
from ghrah.ability.local_content import LocalGrantedContentProvider
from ghrah.ability.versions import capture_ability_version
from ghrah.chat.factory import ChatMessageFactory
from ghrah.context.manager import ContextManager
from ghrah.manifest.errors import ManifestValidationError

ADMIN = AccessIdentity("project", "admin", "control", True)
ALICE = AccessIdentity("project", "alice", "alice-run")
EXAMPLE = Path(__file__).resolve().parents[2] / "examples/ability_content/reporting"


@pytest.fixture
async def container(tmp_path):
    source = tmp_path / "source"
    shutil.copytree(EXAMPLE, source)
    runs = {"alice": "alice-run", "bob": "bob-run"}
    store = await AbilityAccessStore.open(
        tmp_path / "project.db", "project", operators=frozenset({"admin"}), runs=runs.get
    )
    version = capture_ability_version((source / "ability.yaml").read_text(), root=source)
    try:
        await store.commit_version(ADMIN, version)
        await store.select_instance(ADMIN, "reporting", version.digest, tmp_path)
        for agent in runs:
            await store.register_agent(ADMIN, agent)
            await store.grant(
                ADMIN,
                agent,
                GrantAbilityRequest(
                    alias="reports",
                    instance_id="reporting",
                    whole_container=True,
                    allowed_roots=[str(tmp_path)],
                    expected_revision=0,
                ),
            )
        provider = LocalGrantedContentProvider(store, "alice")
        provider.bind_run(runs["alice"])
        yield store, provider, version, source, runs
    finally:
        await store.close()


async def test_content_tree_bytes_context_and_no_operations(container):
    """内容包可读：正文/附件/二进制都进 Context，且没有 Operation 与工具面。"""
    store, provider, version, _, _ = container
    view = await provider.view()
    node = view.abilities[0]
    assert node.alias == "reports"
    assert node.skill.key == "guide"
    assert node.skill.title == "reporting-guide"
    assert node.skill.body_allowed
    assert node.skill.description == "使用获准模板和写作指南整理报告。"
    assert {item.key for item in node.skill.assets} == {"template", "mark"}
    assert {item.key for item in node.skill.references} == {"style", "mark"}
    cm = ContextManager(
        agent_name="alice", message_factory=ChatMessageFactory(), ability_content=provider
    )
    await provider.load_into_context(cm, "reports", "skill/guide")
    attachment = await provider.read_relative("reports", "guide", "references/style.md")
    assert "短段落" in attachment.content
    await provider.load_into_context(cm, "reports", attachment.member)
    messages = await cm.get_llm_messages()
    assert any("# 报告编写" in message.text for message in messages)
    assert any("短段落" in message.text for message in messages)
    for role, expected in (
        ("assets", bytes([0, 255, 16, 128])),
        ("references", bytes([255, 0, 128, 16])),
    ):
        result = await provider.read("reports", f"skill/guide/{role}/mark")
        assert result.encoding == "base64"
        assert base64.b64decode(result.content) == expected
    assert not node.operations
    assert not view.bound_tools
    assert not any(key.startswith("operations/") for key in json.loads(version.manifest_json))
    script = next(item for item in node.skill.scripts if item.key == "render")
    assert script.available is False
    with pytest.raises(AccessError):
        await store.bind_tool(
            ALICE,
            "alice",
            BindToolRequest(
                alias="reports", member="guide", tool_name="guide", expected_revision=view.revision
            ),
        )


async def test_scope_clipping_revoke_and_old_references(container):
    store, provider, version, _, runs = container
    member = "skill/guide/references/style"
    old = await store.resolve(ALICE, "reports", member)
    view = await store.view(ADMIN, "alice")
    await store.grant(
        ADMIN,
        "alice",
        GrantAbilityRequest(
            alias="reports",
            instance_id="reporting",
            skill=SkillReadScope(key="guide", assets=["template"], references=[]),
            expected_revision=view.revision,
        ),
    )
    with pytest.raises(AccessError):
        await store.read_content(ALICE, old, ContentReadRequest())
    assert (await provider.read("reports", "skill/guide")).version_digest == version.digest
    for member in (
        "skill/guide/references/style",
        "skill/guide/assets/mark",
        "operations/read_file",
    ):
        with pytest.raises(AccessError):
            await provider.read("reports", member)
    snapshot = await provider.view()
    assert not snapshot.abilities[0].operations
    assert not snapshot.abilities[0].allowed_roots
    await store.revoke(
        ADMIN,
        "alice",
        RevokeAbilityRequest(
            alias="reports",
            expected_revision=snapshot.revision,
            members=["skill/guide/assets/template"],
        ),
    )
    current = await provider.view()
    assert current.abilities[0].skill.body_allowed
    await store.revoke(
        ADMIN,
        "alice",
        RevokeAbilityRequest(
            alias="reports", expected_revision=current.revision, members=["skill/guide"]
        ),
    )
    assert not (await provider.view()).abilities
    bob = LocalGrantedContentProvider(store, "bob")
    bob.bind_run(runs["bob"])
    assert (await bob.read("reports", "skill/guide")).content


async def test_snapshot_survives_source_deletion_and_store_reopen(container):
    _, provider, _, source, runs = container
    before = await provider.read("reports", "skill/guide")
    (source / "skills/guide/SKILL.md").write_text("uncommitted", newline="\n")
    assert await provider.read("reports", "skill/guide") == before
    shutil.rmtree(source)
    reopened = await AbilityAccessStore.open(
        source.parent / "project.db", "project", operators=frozenset({"admin"}), runs=runs.get
    )
    try:
        restored = LocalGrantedContentProvider(reopened, "alice")
        restored.bind_run(runs["alice"])
        assert await restored.read("reports", "skill/guide") == before
    finally:
        await reopened.close()


async def test_content_only_package_needs_no_file_root_and_upgrade_is_explicit(container):
    """纯内容版本可独立安装。选择新版本后，旧授权和旧引用均失效。"""
    store, provider, version, source, _ = container
    await store.select_instance(ADMIN, "content-only", version.digest, expected_revision=0)
    await store.grant(
        ADMIN,
        "alice",
        GrantAbilityRequest(
            alias="guide", instance_id="content-only", whole_container=True, expected_revision=1
        ),
    )
    before = await provider.read("guide", "skill/guide")
    data = yaml.safe_load((source / "ability.yaml").read_text())
    payload = b"new template"
    (source / "skills/guide/assets/template.txt").write_bytes(payload)
    entry = next(item for item in data["members"] if item["member"].endswith(".guide"))["data"][
        "assets"
    ]["template"]
    entry["size"] = len(payload)
    entry["digest"] = "sha256:" + hashlib.sha256(payload).hexdigest()
    updated = capture_ability_version(yaml.safe_dump(data), root=source)
    assert updated.digest != version.digest
    await store.commit_version(ADMIN, updated)
    assert await provider.read("guide", "skill/guide") == before
    old = await store.resolve(ALICE, "guide", "skill/guide")
    await store.select_instance(ADMIN, "content-only", updated.digest, expected_revision=1)
    with pytest.raises(AccessError):
        await store.read_content(ALICE, old, ContentReadRequest())
    view = await provider.view()
    assert [item.alias for item in view.abilities] == ["reports"]
    await store.grant(
        ADMIN,
        "alice",
        GrantAbilityRequest(
            alias="guide",
            instance_id="content-only",
            whole_container=True,
            expected_revision=view.revision,
        ),
    )
    assert (await provider.read("guide", "skill/guide/assets/template")).content == "new template"


async def test_invalid_whole_grant_is_atomic_and_run_changes_reject_old_reference(container):
    store, _, _, source, runs = container
    before = await store.view(ADMIN, "alice")
    with pytest.raises(AccessError):
        await store.grant(
            ADMIN,
            "alice",
            GrantAbilityRequest(
                alias="invalid",
                instance_id="reporting",
                members=["read_file", "missing"],
                skill=SkillReadScope(key="guide"),
                allowed_roots=[str(source.parent)],
                expected_revision=before.revision,
            ),
        )
    assert await store.view(ADMIN, "alice") == before
    old = await store.resolve(ALICE, "reports", "skill/guide")
    runs["alice"] = "alice-next-run"
    with pytest.raises(AccessError):
        await store.read_content(ALICE, old, ContentReadRequest())


async def test_bounded_reads_revoke_and_sqlite_writer_lock(container, tmp_path):
    store, _, _, _, _ = container
    fence = await store.resolve(ALICE, "reports", "skill/guide")
    writer = await aiosqlite.connect(tmp_path / "project.db", isolation_level=None)
    try:
        await writer.execute("BEGIN IMMEDIATE")
        first = await asyncio.wait_for(
            store.read_content(ALICE, fence, ContentReadRequest(limit=7)), 1
        )
        assert first.byte_count == 7 and first.next_offset == 7
    finally:
        await writer.rollback()
        await writer.close()
    view = await store.view(ADMIN, "alice")
    await store.revoke(
        ADMIN, "alice", RevokeAbilityRequest(alias="reports", expected_revision=view.revision)
    )
    with pytest.raises(AccessError):
        await store.read_content(ALICE, fence, ContentReadRequest(offset=7))
    await store.grant(
        ADMIN,
        "alice",
        GrantAbilityRequest(
            alias="reports",
            instance_id="reporting",
            skill=SkillReadScope(key="guide"),
            expected_revision=view.revision + 1,
        ),
    )
    with pytest.raises(AccessError):
        await store.read_content(ALICE, fence, ContentReadRequest())


async def test_committed_snapshot_ignores_source_change_and_corruption_fails(container):
    """已提交快照不随来源变化；内容损坏明确失败，不静默回退读旧字节。"""
    store, provider, version, source, _ = container
    before = await provider.read("reports", "skill/guide/assets/template")
    (source / "skills/guide/assets/template.txt").write_text(
        "uncommitted", encoding="utf-8", newline="\n"
    )
    assert await provider.read("reports", "skill/guide/assets/template") == before
    entry = json.loads(version.manifest_json)["skill/guide/assets/template"]
    await store._db.execute(
        "UPDATE ability_content SET data=? WHERE digest=?", (b"corrupt", entry["digest"])
    )
    with pytest.raises(AccessError):
        await provider.read("reports", "skill/guide/assets/template")


@pytest.mark.parametrize(
    "mutation",
    [
        "absolute",
        "parent",
        "symlink",
        "dangling",
        "skill-unknown-field",
        "oversize",
        "bad-digest",
    ],
)
def test_import_rejects_invalid_content(tmp_path, mutation):
    source = tmp_path / "source"
    shutil.copytree(EXAMPLE, source)
    data = yaml.safe_load((source / "ability.yaml").read_text())
    guide = next(item for item in data["members"] if item["member"].endswith(".guide"))["data"]
    limits = CaptureLimits()
    if mutation in {"absolute", "parent"}:
        guide["assets"]["template"]["path"] = (
            "/etc/passwd" if mutation == "absolute" else "../outside"
        )
    elif mutation == "symlink":
        link = source / "skills/guide/assets/template.txt"
        link.unlink()
        try:
            link.symlink_to("/etc/passwd")
        except OSError as exc:  # 无符号链接权限的 Windows 环境跳过该变体
            pytest.skip(f"当前环境不允许创建符号链接: {exc}")
    elif mutation == "dangling":
        body = source / "skills/guide/SKILL.md"
        body.write_text(body.read_text() + "\n[missing](references/missing.md)\n", newline="\n")
    elif mutation == "skill-unknown-field":
        guide["mystery"] = True
    elif mutation == "oversize":
        limits = CaptureLimits(file_bytes=1)
    elif mutation == "bad-digest":
        guide["assets"]["template"]["digest"] = "sha256:" + "0" * 64
    with pytest.raises((ValueError, OSError, ManifestValidationError)):
        capture_ability_version(yaml.safe_dump(data), root=source, limits=limits)


def test_version_captures_index_metadata_and_unlinked_resources(tmp_path):
    """索引是成员事实的唯一来源；正文未链接的声明文件也进清单，索引外文件不进。"""
    source = tmp_path / "source"
    shutil.copytree(EXAMPLE, source)
    (source / "skills/guide/assets/orphan.txt").write_text("orphan", encoding="utf-8", newline="\n")
    version = capture_ability_version((source / "ability.yaml").read_text(), root=source)
    manifest = json.loads(version.manifest_json)
    assert version.definition().skills["guide"].title == "reporting-guide"
    # 正文只链接了 references/style.md；template/mark 不是正文链接，但索引声明了
    # 它们，因此都按索引进清单。
    assert {"skill/guide/assets/template", "skill/guide/assets/mark"} <= set(manifest)
    # v1 不再把索引外的文件放进内容清单，但目录里的普通文件仍算进版本身份。
    assert "skill/guide/assets/orphan" not in manifest
    assert version.digest == version.package_digest
    cleared = replace(version, manifest_json="{}")
    assert cleared.expected_digest() == version.digest
    orphan = source / "skills/guide/assets/orphan.txt"
    orphan.unlink()
    without_orphan = capture_ability_version((source / "ability.yaml").read_text(), root=source)
    assert without_orphan.digest != version.digest


async def test_describe_and_partial_content_revoke_keep_remaining_content(container):
    """describe 不回传正文；部分内容 revoke 保留其余可见性，且不产生工具选择。"""
    store, _, _, _, _ = container
    fence = await store.resolve(ALICE, "reports", "skill/guide")
    metadata = await store.describe_content(ALICE, fence)
    assert metadata.member == "skill/guide"
    assert metadata.media_type == "text/markdown"
    assert not hasattr(metadata, "content")
    view = await store.view(ADMIN, "alice")
    with pytest.raises(AccessError):
        # 内容成员不是 Operation，不能进工具面。
        await store.bind_tool(
            ALICE,
            "alice",
            BindToolRequest(
                alias="reports", member="guide", tool_name="guide", expected_revision=view.revision
            ),
        )
    revoked = await store.revoke(
        ADMIN,
        "alice",
        RevokeAbilityRequest(
            alias="reports",
            members=["skill/guide/assets/template"],
            expected_revision=view.revision,
        ),
    )
    node = revoked.abilities[0]
    assert node.skill is not None and node.skill.body_allowed
    assert {item.key for item in node.skill.assets} == {"mark"}
    assert revoked.bound_tools == []


def test_capture_handles_path_replacement_without_following_symlink(tmp_path, monkeypatch):
    from ghrah.ability import content

    source = tmp_path / "source"
    shutil.copytree(EXAMPLE, source)
    probe = tmp_path / "symlink-probe"
    try:
        probe.symlink_to(tmp_path / "probe-target")
    except OSError as exc:  # Windows 未开启开发者模式/无管理员时不允创建符号链接
        pytest.skip(f"当前环境不允许创建符号链接: {exc}")
    probe.unlink()
    original = content.os.open
    swapped = False

    def replace_before_open(path, flags, *args, **kwargs):
        nonlocal swapped
        # POSIX 传相对文件名，可移植实现传绝对路径：按主文件名匹配，两种口径都覆盖。
        if Path(path).name == "template.txt" and not swapped:
            swapped = True
            (source / "skills/guide/assets/template.txt").unlink()
            (source / "skills/guide/assets/template.txt").symlink_to("/etc/passwd")
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(content.os, "open", replace_before_open)
    with pytest.raises(OSError):
        capture_ability_version((source / "ability.yaml").read_text(), root=source)
    assert swapped


def test_standard_capture_checks_frontmatter_name_and_rejects_duplicate_yaml(tmp_path):
    """v1 正文只用于核对 name；重复键 YAML 在解析期就被拒绝。"""
    source = tmp_path / "source"
    shutil.copytree(EXAMPLE, source)
    version = capture_ability_version((source / "ability.yaml").read_text(), root=source)
    assert not version.definition().operations
    assert version.definition().skills["guide"].title == "reporting-guide"
    with pytest.raises(ManifestValidationError, match="重复键"):
        capture_ability_version(
            (source / "ability.yaml").read_text() + "\nmembers: {}\n", root=source
        )
    body = source / "skills/guide/SKILL.md"
    body.write_text(
        body.read_text().replace("name: guide", "name: other"), encoding="utf-8", newline="\n"
    )
    with pytest.raises(ValueError, match="不一致"):
        capture_ability_version((source / "ability.yaml").read_text(), root=source)


async def test_manifest_corruption_does_not_read_another_blob(container):
    store, provider, version, _, _ = container
    manifest = json.loads(version.manifest_json)
    manifest["skill/guide/assets/mark"] = manifest["skill/guide/references/mark"]
    await store._db.execute(
        "UPDATE ability_versions SET manifest=? WHERE digest=?",
        (json.dumps(manifest), version.digest),
    )
    with pytest.raises(AccessError):
        await provider.read("reports", "skill/guide/assets/mark")


def test_builtin_source_queries_use_the_prepared_snapshot(monkeypatch):
    from ghrah.ability.loading import ability_catalog
    from ghrah.ability.source import BuiltinAbilitySource

    source = BuiltinAbilitySource()

    def no_scan(*args, **kwargs):
        raise AssertionError("query must not scan sources")

    monkeypatch.setattr(ability_catalog, "load_all_builtin_manifests", no_scan)
    monkeypatch.setattr(ability_catalog, "builtin_handlers", no_scan)
    assert source.list_abilities()
    assert source.load_builtin("read_file").full_name == "ghrah.fs.read_file"
    assert source.create_operation("ghrah.fs.read_file").name == "read_file"


async def test_schema_two_requires_explicit_identity_reset(tmp_path):
    from ghrah.ability.versions import capture_file_version

    path = tmp_path / "legacy.db"
    store = await AbilityAccessStore.open(
        path, "project", operators=frozenset({"admin"}), runs=lambda _: "alice-run"
    )
    version = capture_file_version()
    await store.commit_version(ADMIN, version)
    await store.register_agent(ADMIN, "alice")
    await store.select_instance(ADMIN, "files", version.digest, tmp_path)
    await store.grant(
        ADMIN,
        "alice",
        GrantAbilityRequest(
            alias="files",
            instance_id="files",
            members=["read_file"],
            allowed_roots=[str(tmp_path)],
            expected_revision=0,
        ),
    )
    await store.close()
    db = await aiosqlite.connect(path)
    await db.executescript("""
        ALTER TABLE ability_versions DROP COLUMN manifest;
        ALTER TABLE ability_grants DROP COLUMN content;
        DROP TABLE ability_tree_schema;
        CREATE TABLE ability_tree_schema(version INTEGER PRIMARY KEY CHECK(version=2));
        INSERT INTO ability_tree_schema VALUES(2);
    """)
    await db.close()
    with pytest.raises(ValueError, match="稳定 Agent ID"):
        await AbilityAccessStore.open(
            path, "project", operators=frozenset({"admin"}), runs=lambda _: "alice-run"
        )


def test_portable_capture_rejects_file_replaced_between_stat_and_open(tmp_path, monkeypatch):
    """可移植实现用"打开后复核文件身份"兜住 stat 与 open 之间的替换。"""
    from ghrah.ability import content

    if hasattr(os, "O_DIRECTORY"):
        pytest.skip("POSIX 走 dir_fd + NOFOLLOW 实现，本用例只覆盖可移植分支")
    root = tmp_path / "pkg"
    (root / "assets").mkdir(parents=True)
    target = root / "assets" / "template.txt"
    target.write_text("original", encoding="utf-8", newline="\n")
    original = content.os.open
    replaced = False

    def replace_before_open(path, flags, *args, **kwargs):
        nonlocal replaced
        if Path(path).name == "template.txt" and not replaced:
            replaced = True
            target.unlink()
            target.write_text("replaced", encoding="utf-8", newline="\n")
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(content.os, "open", replace_before_open)

    with pytest.raises(OSError, match="打开期间文件被替换"):
        content._capture_bytes_portable(root, "assets/template.txt", 1024)
    assert replaced
