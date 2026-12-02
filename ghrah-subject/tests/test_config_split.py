# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""SubjectConfig 配置拆分测试。

覆盖：
- flat 字段向后兼容（旧构造调用零改动）
- slice 派生关系（未显式传入时由 flat 字段派生）
- slice 显式覆盖
- slice property 非 Optional（mypy 友好）
- transport kind / enabled_third_party_units 默认值
- from_env() 扩展（新 env var + 回退行为）
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ghrah.subject.config import (
    AbilityConfig,
    CoreConnectionConfig,
    CoreTransportConfig,
    HITLPolicyConfig,
    ManifestConfig,
    MediaConfig,
    PersistenceConfig,
    PluginTrustConfig,
    ProjectConfig,
    SandboxUnitConfig,
    SubjectConfig,
    TransportKindConfig,
)


def test_ability_install_root_is_explicit(monkeypatch, tmp_path):
    """安装根默认关闭，由部署显式指定，拒绝相对路径。"""
    monkeypatch.delenv("GHRAH_SUBJECT_ABILITY_INSTALL_ROOT", raising=False)
    assert SubjectConfig.from_env().ability.install_root is None
    monkeypatch.setenv("GHRAH_SUBJECT_ABILITY_SOURCE", "builtin")
    monkeypatch.setenv("GHRAH_SUBJECT_ABILITY_INSTALL_ROOT", str(tmp_path))
    assert SubjectConfig.from_env().ability.install_root == str(tmp_path)
    with pytest.raises(ValueError, match="绝对路径"):
        AbilityConfig(install_root="relative")
    assert SubjectConfig(
        ability=AbilityConfig(install_root=str(tmp_path))
    ).ability.install_root == str(tmp_path)


def test_ability_filesystem_roots_from_environment(monkeypatch, tmp_path):
    import json

    roots = [str(tmp_path / "workspace"), str(tmp_path / "repo")]
    monkeypatch.setenv("GHRAH_SUBJECT_ABILITY_FILESYSTEM_ROOTS", json.dumps(roots))
    assert set(SubjectConfig.from_env().ability.filesystem_roots) == set(roots)
    for invalid in ('"/tmp"', '["relative"]', "[null]"):
        monkeypatch.setenv("GHRAH_SUBJECT_ABILITY_FILESYSTEM_ROOTS", invalid)
        with pytest.raises(ValueError, match="绝对路径列表"):
            SubjectConfig.from_env()


class TestFlatFieldCompat:
    """旧 flat 字段保留，旧构造调用零改动。"""

    def test_default_flat_fields_present(self) -> None:
        config = SubjectConfig()
        assert config.workspace_root is not None and config.workspace_root != ""
        assert config.db_path is not None and config.db_path != ""
        assert config.manifest_root is not None and config.manifest_root != ""
        assert isinstance(config.hitl_policy, HITLPolicyConfig)
        assert isinstance(config.core, CoreTransportConfig)
        assert config.log_level == "INFO"

    def test_core_connection_config_is_alias_of_core_transport_config(self) -> None:
        # 别名兼容：CoreConnectionConfig 即 CoreTransportConfig
        assert CoreConnectionConfig is CoreTransportConfig

    def test_core_connection_config_constructible(self) -> None:
        # 旧外部代码 CoreConnectionConfig(url=..., command_timeout=...) 仍可用
        cc = CoreConnectionConfig(url="ws://example:1234/ws", command_timeout=42)
        assert cc.url == "ws://example:1234/ws"
        assert cc.command_timeout == 42

    def test_legacy_construction_unchanged(self, tmp_path: Path) -> None:
        # 模拟 scripts/start_all.py:185 的构造调用（零改动）
        config = SubjectConfig(
            workspace_root=str(tmp_path / "ws"),
            db_path=str(tmp_path / "subject.db"),
            hitl_policy=HITLPolicyConfig(
                auto_approve_abilities=["conversation", "read_file"],
                require_approval_by_default=True,
            ),
            core=CoreConnectionConfig(
                url="ws://core:4111/ws",
                command_timeout=300,
            ),
        )
        assert config.workspace_root == str(tmp_path / "ws")
        assert config.db_path == str(tmp_path / "subject.db")
        assert config.core.url == "ws://core:4111/ws"
        assert config.core.command_timeout == 300
        assert config.hitl_policy.auto_approve_abilities == ["conversation", "read_file"]


class TestSliceDerivation:
    """未显式传入 slice 时，由 flat 字段派生。"""

    def test_persistence_slice_derived(self, tmp_path: Path) -> None:
        config = SubjectConfig(db_path=str(tmp_path / "test.db"))
        assert config.persistence.db_path == str(tmp_path / "test.db")

    def test_sandbox_slice_derived_from_workspace_root(self, tmp_path: Path) -> None:
        config = SubjectConfig(workspace_root=str(tmp_path / "ws"))
        assert config.sandbox.workspace_root == str(tmp_path / "ws")

    def test_sandbox_default_timeout_derives_from_core(self) -> None:
        # 默认派生：sandbox.default_timeout == core.command_timeout
        config = SubjectConfig()
        assert config.sandbox.default_timeout == config.core.command_timeout

    def test_sandbox_default_timeout_derives_from_custom_core(self) -> None:
        config = SubjectConfig(core=CoreTransportConfig(command_timeout=99.0))
        assert config.sandbox.default_timeout == 99.0

    def test_manifest_slice_derived(self, tmp_path: Path) -> None:
        config = SubjectConfig(manifest_root=str(tmp_path / "manifests"))
        assert config.manifest.manifest_root == str(tmp_path / "manifests")

    def test_hitl_slice_derived_from_hitl_policy(self) -> None:
        policy = HITLPolicyConfig(auto_approve_abilities=["x"])
        config = SubjectConfig(hitl_policy=policy)
        # hitl slice 从 hitl_policy flat 字段派生（同一对象）
        assert config.hitl is policy


class TestSliceExplicitOverride:
    """slice 可显式传入，覆盖 flat 派生。"""

    def test_persistence_slice_explicit(self, tmp_path: Path) -> None:
        config = SubjectConfig(
            db_path=str(tmp_path / "flat.db"),
            persistence_slice=PersistenceConfig(db_path=str(tmp_path / "slice.db")),
        )
        assert config.persistence.db_path == str(tmp_path / "slice.db")

    def test_sandbox_slice_explicit(self, tmp_path: Path) -> None:
        config = SubjectConfig(
            workspace_root=str(tmp_path / "flat-ws"),
            sandbox_slice=SandboxUnitConfig(
                workspace_root=str(tmp_path / "slice-ws"),
                default_timeout=42.0,
            ),
        )
        assert config.sandbox.workspace_root == str(tmp_path / "slice-ws")
        assert config.sandbox.default_timeout == 42.0

    def test_manifest_slice_explicit(self, tmp_path: Path) -> None:
        config = SubjectConfig(
            manifest_root=str(tmp_path / "flat-man"),
            manifest_slice=ManifestConfig(manifest_root=str(tmp_path / "slice-man")),
        )
        assert config.manifest.manifest_root == str(tmp_path / "slice-man")

    def test_hitl_slice_explicit(self) -> None:
        slice_policy = HITLPolicyConfig(auto_approve_abilities=["slice-ability"])
        flat_policy = HITLPolicyConfig(auto_approve_abilities=["flat-ability"])
        config = SubjectConfig(
            hitl_policy=flat_policy,
            hitl_slice=slice_policy,
        )
        # 显式传入的 slice 优先
        assert config.hitl is slice_policy
        # flat 字段不变
        assert config.hitl_policy is flat_policy


class TestSliceNonOptional:
    """slice property 非 Optional（mypy strict 友好）。"""

    def test_persistence_property_non_optional(self) -> None:
        config = SubjectConfig()
        assert type(config.persistence) is PersistenceConfig

    def test_sandbox_property_non_optional(self) -> None:
        config = SubjectConfig()
        assert type(config.sandbox) is SandboxUnitConfig

    def test_manifest_property_non_optional(self) -> None:
        config = SubjectConfig()
        assert type(config.manifest) is ManifestConfig

    def test_hitl_property_non_optional(self) -> None:
        config = SubjectConfig()
        assert type(config.hitl) is HITLPolicyConfig


class TestTransportKind:
    """transport kind 配置。"""

    def test_default_transport(self) -> None:
        config = SubjectConfig()
        assert config.transport.core == "websocket"
        assert config.transport.observer == "websocket"

    def test_transport_explicit(self) -> None:
        config = SubjectConfig(
            transport=TransportKindConfig(core="grpc", observer="http"),
        )
        assert config.transport.core == "grpc"
        assert config.transport.observer == "http"


class TestEnabledThirdPartyUnits:
    """enabled_third_party_units allowlist。"""

    def test_default_empty_allowlist(self) -> None:
        config = SubjectConfig()
        assert config.enabled_third_party_units == []

    def test_explicit_allowlist(self) -> None:
        config = SubjectConfig(enabled_third_party_units=["foo", "bar"])
        assert config.enabled_third_party_units == ["foo", "bar"]


class TestFromEnv:
    """from_env() 环境变量加载 + 回退行为。"""

    def test_from_env_default(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # 清除所有相关 env，验证默认值
        env_keys = [
            "GHRAH_SUBJECT_WORKSPACE_ROOT",
            "GHRAH_SUBJECT_DB_PATH",
            "GHRAH_SUBJECT_MANIFEST_ROOT",
            "GHRAH_SUBJECT_LOG_LEVEL",
            "GHRAH_SUBJECT_CORE_URL",
            "GHRAH_SUBJECT_CORE_COMMAND_TIMEOUT",
            "GHRAH_SUBJECT_SANDBOX_DEFAULT_TIMEOUT",
            "GHRAH_SUBJECT_ABILITY_HITL_TIMEOUT",
            "GHRAH_SUBJECT_HITL_WAIT_TIMEOUT",
            "GHRAH_SUBJECT_TRANSPORT_CORE_KIND",
            "GHRAH_SUBJECT_TRANSPORT_OBSERVER_KIND",
            "GHRAH_SUBJECT_ENABLED_UNITS",
            "GHRAH_SUBJECT_PROJECT_DEFAULT_ROOT_LOCATOR_TEMPLATE",
        ]
        for key in env_keys:
            monkeypatch.delenv(key, raising=False)

        caplog.set_level(logging.WARNING, logger="ghrah.subject.config")

        config = SubjectConfig.from_env()
        assert config.log_level == "INFO"
        assert config.core.url == "ws://localhost:4111/ws"
        assert config.hitl.wait_timeout == -1.0
        assert config.core.command_timeout == 300.0
        assert config.transport.core == "websocket"
        assert config.transport.observer == "websocket"
        assert config.enabled_third_party_units == []
        assert config.project.default_root_locator_template == "~/.ghrah/projects/{project_id}"
        assert "GHRAH_SUBJECT_SANDBOX_DEFAULT_TIMEOUT" not in caplog.text

    def test_from_env_flat_fields(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_WORKSPACE_ROOT", str(tmp_path / "env-ws"))
        monkeypatch.setenv("GHRAH_SUBJECT_DB_PATH", str(tmp_path / "env.db"))
        monkeypatch.setenv("GHRAH_SUBJECT_MANIFEST_ROOT", str(tmp_path / "env-man"))
        monkeypatch.setenv("GHRAH_SUBJECT_LOG_LEVEL", "DEBUG")

        config = SubjectConfig.from_env()
        assert config.workspace_root == str(tmp_path / "env-ws")
        assert config.db_path == str(tmp_path / "env.db")
        assert config.manifest_root == str(tmp_path / "env-man")
        assert config.log_level == "DEBUG"

    def test_from_env_project_root_template(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(
            "GHRAH_SUBJECT_PROJECT_DEFAULT_ROOT_LOCATOR_TEMPLATE",
            "/srv/ghrah/projects/{project_id}",
        )
        config = SubjectConfig.from_env()
        assert config.project.default_root_locator_template == "/srv/ghrah/projects/{project_id}"

    def test_from_env_project_bootstrap_locator_derived(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """未显式给 locator 时，从 workspace_root 派生默认项目工作区。"""
        monkeypatch.setenv("GHRAH_SUBJECT_WORKSPACE_ROOT", str(tmp_path / "ws"))
        monkeypatch.delenv("GHRAH_SUBJECT_PROJECT_BOOTSTRAP_WORKSPACE_LOCATOR", raising=False)

        config = SubjectConfig.from_env()
        # 派生值可能混用平台分隔符：统一成 POSIX 分隔符再比较，
        # 否则 Windows 上 '\\ws\\projects/default' 与纯反斜杠期望值不等。
        assert (
            config.project.bootstrap_workspace_locator.replace("\\", "/")
            == (tmp_path / "ws" / "projects" / "default").as_posix()
        )

    def test_from_env_project_bootstrap_locator_explicit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(
            "GHRAH_SUBJECT_PROJECT_BOOTSTRAP_WORKSPACE_LOCATOR", "/srv/ghrah/ws/default"
        )

        config = SubjectConfig.from_env()
        assert config.project.bootstrap_workspace_locator == "/srv/ghrah/ws/default"

    def test_project_slice_empty_locator_derived(self, tmp_path: Path) -> None:
        """显式传入空 locator 的切片也要派生，避免 from_env 路径漏配。"""
        config = SubjectConfig(
            workspace_root=str(tmp_path / "ws"),
            project_slice=ProjectConfig(bootstrap_workspace_locator=""),
        )
        assert (
            config.project.bootstrap_workspace_locator.replace("\\", "/")
            == (tmp_path / "ws" / "projects" / "default").as_posix()
        )

    def test_from_env_sandbox_timeout_fallback_to_core(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 不设 SANDBOX_DEFAULT_TIMEOUT，应回退到 core.command_timeout
        monkeypatch.setenv("GHRAH_SUBJECT_CORE_COMMAND_TIMEOUT", "123.0")
        monkeypatch.delenv("GHRAH_SUBJECT_SANDBOX_DEFAULT_TIMEOUT", raising=False)

        config = SubjectConfig.from_env()
        assert config.sandbox.default_timeout == 123.0

    def test_from_env_sandbox_timeout_override(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_CORE_COMMAND_TIMEOUT", "123.0")
        monkeypatch.setenv("GHRAH_SUBJECT_SANDBOX_DEFAULT_TIMEOUT", "456.0")

        config = SubjectConfig.from_env()
        assert config.sandbox.default_timeout == 456.0

    @pytest.mark.parametrize(
        ("settings", "expected"),
        [
            ({"CORE_COMMAND_TIMEOUT": "123.0"}, 123.0),
            ({"CORE_COMMAND_TIMEOUT": "123.0", "ABILITY_HITL_TIMEOUT": "42.5"}, 42.5),
            ({"CORE_COMMAND_TIMEOUT": "123.0", "HITL_WAIT_TIMEOUT": "-1"}, -1.0),
            ({"HITL_WAIT_TIMEOUT": "90"}, 90.0),
        ],
    )
    def test_from_env_hitl_wait_timeout_migration(self, monkeypatch, settings, expected) -> None:
        for name in ("HITL_WAIT_TIMEOUT", "ABILITY_HITL_TIMEOUT", "CORE_COMMAND_TIMEOUT"):
            monkeypatch.delenv(f"GHRAH_SUBJECT_{name}", raising=False)
        for name, value in settings.items():
            monkeypatch.setenv(f"GHRAH_SUBJECT_{name}", value)

        config = SubjectConfig.from_env()
        assert config.hitl.wait_timeout == expected
        assert config.core.command_timeout == float(settings.get("CORE_COMMAND_TIMEOUT", "300"))

    def test_core_factory_uses_hitl_slice_wait_timeout(self, tmp_path: Path) -> None:
        from ghrah.subject.core_cluster.registry import default_core_unit_factory

        config = SubjectConfig(
            hitl_slice=HITLPolicyConfig(wait_timeout=123),
            core=CoreTransportConfig(command_timeout=45),
        )
        core_config = default_core_unit_factory(config).build_config("pid-1", tmp_path.as_uri())

        assert core_config.hitl_timeout == 123
        assert config.sandbox.default_timeout == 45
        assert SubjectConfig(core=config.core).hitl.wait_timeout == -1

    def test_from_env_transport_kind(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_TRANSPORT_CORE_KIND", "grpc")
        monkeypatch.setenv("GHRAH_SUBJECT_TRANSPORT_OBSERVER_KIND", "http")

        config = SubjectConfig.from_env()
        assert config.transport.core == "grpc"
        assert config.transport.observer == "http"

    def test_from_env_enabled_units_csv(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_ENABLED_UNITS", "foo, bar ,baz")

        config = SubjectConfig.from_env()
        assert config.enabled_third_party_units == ["foo", "bar", "baz"]

    def test_from_env_enabled_units_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("GHRAH_SUBJECT_ENABLED_UNITS", raising=False)

        config = SubjectConfig.from_env()
        assert config.enabled_third_party_units == []

    def test_from_env_hitl_alias_unchanged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # 回归保护：GHRAH_SUBJECT_HITL_* 行为不变
        monkeypatch.setenv("GHRAH_SUBJECT_HITL_AUTO_APPROVE_ABILITIES", "a,b")
        monkeypatch.setenv("GHRAH_SUBJECT_HITL_REQUIRE_APPROVAL", "false")
        monkeypatch.setenv("GHRAH_SUBJECT_HITL_ALLOWED_PATHS", "/p1;/p2")
        monkeypatch.setenv("GHRAH_SUBJECT_HITL_WORKSPACE_ROOT", "/hitl-ws")

        config = SubjectConfig.from_env()
        assert config.hitl_policy.auto_approve_abilities == ["a", "b"]
        assert config.hitl_policy.require_approval_by_default is False
        assert config.hitl_policy.allowed_paths == ["/p1", "/p2"]
        assert config.hitl_policy.workspace_root == "/hitl-ws"
        # hitl slice 与 flat 字段一致（from_env 未显式传 hitl_slice，由 flat 派生）
        assert config.hitl is config.hitl_policy

    def test_from_env_sandbox_workspace_derived(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_WORKSPACE_ROOT", str(tmp_path / "env-ws2"))

        config = SubjectConfig.from_env()
        assert config.sandbox.workspace_root == str(tmp_path / "env-ws2")

    def test_from_env_safe_extra_commands(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """safe 白名单扩展 env：GHRAH_SUBJECT_SAFE_EXTRA_COMMANDS / _SUB_COMMANDS。"""
        monkeypatch.setenv("GHRAH_SUBJECT_SAFE_EXTRA_COMMANDS", "pnpm, make; just")
        monkeypatch.setenv("GHRAH_SUBJECT_SAFE_EXTRA_SUB_COMMANDS", "pnpm:test,type-check; uv:run")

        config = SubjectConfig.from_env()
        assert config.hitl_policy.safe_extra_commands == ["pnpm", "make", "just"]
        assert config.hitl_policy.safe_extra_sub_commands == {
            "pnpm": ["test", "type-check"],
            "uv": ["run"],
        }

    def test_from_env_safe_extra_commands_default_empty(self) -> None:
        config = SubjectConfig.from_env()
        assert config.hitl_policy.safe_extra_commands == []
        assert config.hitl_policy.safe_extra_sub_commands == {}

    def test_from_env_hitl_circuit_defaults(self) -> None:
        """连续超时熔断 env：默认禁用（零隐式），显式设置生效。"""
        config = SubjectConfig.from_env()
        assert config.hitl_policy.hitl_consecutive_timeout_limit == 0
        assert config.hitl_policy.hitl_degraded_timeout == 30.0

    def test_from_env_hitl_circuit_configured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_HITL_CONSECUTIVE_TIMEOUT_LIMIT", "3")
        monkeypatch.setenv("GHRAH_SUBJECT_HITL_DEGRADED_TIMEOUT", "15.5")

        config = SubjectConfig.from_env()
        assert config.hitl_policy.hitl_consecutive_timeout_limit == 3
        assert config.hitl_policy.hitl_degraded_timeout == 15.5

    def test_from_env_environment_injection_default_off(self) -> None:
        """环境注入 env：默认关（零隐式）。"""
        config = SubjectConfig.from_env()
        assert config.hitl_policy.environment_injection is False

    def test_from_env_environment_injection_enabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_ENVIRONMENT_INJECTION", "true")
        config = SubjectConfig.from_env()
        assert config.hitl_policy.environment_injection is True

    def test_from_env_environment_injection_truthy_variants(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """truthy 变体（1/yes）识别；非 truthy 值保持关闭。"""
        monkeypatch.setenv("GHRAH_SUBJECT_ENVIRONMENT_INJECTION", "1")
        assert SubjectConfig.from_env().hitl_policy.environment_injection is True
        monkeypatch.setenv("GHRAH_SUBJECT_ENVIRONMENT_INJECTION", "Yes")
        assert SubjectConfig.from_env().hitl_policy.environment_injection is True
        monkeypatch.setenv("GHRAH_SUBJECT_ENVIRONMENT_INJECTION", "false")
        assert SubjectConfig.from_env().hitl_policy.environment_injection is False

    def test_plugin_trust_default_empty(self) -> None:
        """plugin_trust slice：默认空清单（零隐式，发现 ≠ 信任）。"""
        config = SubjectConfig()
        assert config.plugin_trust.discoverable == []
        assert config.plugin_trust.trust_set == frozenset()

    def test_from_env_plugin_trust(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_PLUGIN_TRUST", "task-commit-attribution, demo-plugin")
        config = SubjectConfig.from_env()
        assert config.plugin_trust.discoverable == [
            "task-commit-attribution",
            "demo-plugin",
        ]

    def test_from_env_plugin_trust_default_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("GHRAH_SUBJECT_PLUGIN_TRUST", raising=False)
        assert SubjectConfig.from_env().plugin_trust.discoverable == []

    def test_plugin_trust_slice_explicit(self) -> None:
        config = SubjectConfig(
            plugin_trust_slice=PluginTrustConfig(discoverable=["a", "b"]),
        )
        assert config.plugin_trust.trust_set == frozenset({"a", "b"})

    def test_taskstore_defaults(self) -> None:
        """taskstore slice：默认启用 + 默认路径（零隐式，enabled=False 不挂载 unit）。"""
        config = SubjectConfig()
        assert config.taskstore.enabled is True
        assert config.taskstore.db_path.endswith("taskstore.sqlite3")

    def test_from_env_taskstore(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_TASKSTORE_ENABLED", "false")
        monkeypatch.setenv("GHRAH_SUBJECT_TASKSTORE_DB", "/tmp/ts/x.sqlite3")
        config = SubjectConfig.from_env()
        assert config.taskstore.enabled is False
        assert config.taskstore.db_path == "/tmp/ts/x.sqlite3"

    def test_from_env_taskstore_defaults(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("GHRAH_SUBJECT_TASKSTORE_ENABLED", raising=False)
        monkeypatch.delenv("GHRAH_SUBJECT_TASKSTORE_DB", raising=False)
        config = SubjectConfig.from_env()
        assert config.taskstore.enabled is True

    def test_media_defaults(self) -> None:
        """media slice：默认开放 + 64 MiB 上限 + 常用 MIME 前缀 + Range 开启。"""
        media = SubjectConfig().media
        assert media.enabled is True
        assert media.max_upload_bytes == 64 * 1024 * 1024
        assert {"image/", "audio/", "video/", "text/", "application/"} == set(
            media.allowed_mime_prefixes
        )
        assert media.range_requests is True

    def test_media_slice_explicit(self) -> None:
        config = SubjectConfig(
            media_slice=MediaConfig(
                enabled=False,
                max_upload_bytes=1024,
                allowed_mime_prefixes=(),
                range_requests=False,
            )
        )
        assert config.media.enabled is False
        assert config.media.max_upload_bytes == 1024
        assert config.media.allowed_mime_prefixes == ()
        assert config.media.range_requests is False

    def test_from_env_media(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_MEDIA_ENABLED", "false")
        monkeypatch.setenv("GHRAH_SUBJECT_MEDIA_MAX_UPLOAD_BYTES", "4096")
        monkeypatch.setenv("GHRAH_SUBJECT_MEDIA_ALLOWED_MIME_PREFIXES", "video/, IMAGE/")
        monkeypatch.setenv("GHRAH_SUBJECT_MEDIA_RANGE_REQUESTS", "false")
        media = SubjectConfig.from_env().media
        assert media.enabled is False
        assert media.max_upload_bytes == 4096
        assert media.allowed_mime_prefixes == ("video/", "image/")
        assert media.range_requests is False

    def test_from_env_media_defaults(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in (
            "GHRAH_SUBJECT_MEDIA_ENABLED",
            "GHRAH_SUBJECT_MEDIA_MAX_UPLOAD_BYTES",
            "GHRAH_SUBJECT_MEDIA_ALLOWED_MIME_PREFIXES",
            "GHRAH_SUBJECT_MEDIA_RANGE_REQUESTS",
        ):
            monkeypatch.delenv(name, raising=False)
        media = SubjectConfig.from_env().media
        assert media.enabled is True
        assert media.max_upload_bytes == 64 * 1024 * 1024
        assert media.range_requests is True

    def test_from_env_media_empty_prefixes_means_unrestricted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_MEDIA_ALLOWED_MIME_PREFIXES", "")
        assert SubjectConfig.from_env().media.allowed_mime_prefixes == ()

    def test_from_env_media_invalid_max_falls_back(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_MEDIA_MAX_UPLOAD_BYTES", "not-a-number")
        assert SubjectConfig.from_env().media.max_upload_bytes == 64 * 1024 * 1024

    def test_from_env_reports_retired_skill_root(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_SKILL_ROOT", "/srv/ghrah/skill-ability")
        SubjectConfig.from_env()
        assert "GHRAH_SUBJECT_SKILL_ROOT has been retired" in caplog.text

    def test_ability_source_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """默认使用 v1 能力来源。"""
        monkeypatch.delenv("GHRAH_SUBJECT_ABILITY_SOURCE", raising=False)
        assert SubjectConfig.from_env().ability_source == "builtin"

    def test_observer_http_api_enabled_by_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("GHRAH_SUBJECT_OBSERVER_HTTP_API_ENABLED", raising=False)
        assert SubjectConfig().observer_http_api_enabled is True
        assert SubjectConfig.from_env().observer_http_api_enabled is True

    @pytest.mark.parametrize("raw", ["false", "0", "no"])
    def test_observer_http_api_disabled_from_environment(
        self, monkeypatch: pytest.MonkeyPatch, raw: str
    ) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_OBSERVER_HTTP_API_ENABLED", raw)
        assert SubjectConfig.from_env().observer_http_api_enabled is False

    def test_from_env_ability_source(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_ABILITY_SOURCE", "BUILTIN")
        assert SubjectConfig.from_env().ability_source == "builtin"

    def test_invalid_ability_source_rejected(self) -> None:
        """未知值和已退役来源在装配前报错。"""
        with pytest.raises(ValueError, match="unknown ability source mode"):
            SubjectConfig(ability_source="new")
        with pytest.raises(ValueError, match="only builtin"):
            SubjectConfig(ability_source="legacy")


class TestAbilityGrantPolicy:
    """启动期授权策略是 SubjectConfig 的显式字段：未配置即不授予。"""

    def test_default_is_no_grant(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("GHRAH_SUBJECT_ABILITY_GRANT_POLICY", raising=False)
        assert SubjectConfig().ability_grant_policy is None
        assert SubjectConfig.from_env().ability_grant_policy is None

    def test_explicit_policy_is_kept_as_is(self) -> None:
        from ghrah.ability.access.policy import GrantPolicy, GrantRule

        policy = GrantPolicy(mode="replace", rules=(GrantRule(package="acme.tools"),))
        assert SubjectConfig(ability_grant_policy=policy).ability_grant_policy is policy

    def test_non_policy_value_is_rejected(self) -> None:
        with pytest.raises(TypeError, match="GrantPolicy"):
            SubjectConfig(ability_grant_policy={"rules": []})  # type: ignore[arg-type]

    def test_from_env_parses_inline_json(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(
            "GHRAH_SUBJECT_ABILITY_GRANT_POLICY",
            '{"mode": "merge", "rules": [{"package": "demo", "skill": "guide",'
            ' "script": "run", "available": true}]}',
        )
        policy = SubjectConfig.from_env().ability_grant_policy
        assert policy is not None and policy.mode == "merge"
        assert policy.rules[0].member == "skill/guide/scripts/run"
        assert policy.rules[0].available is True

    def test_from_env_invalid_policy_fails_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GHRAH_SUBJECT_ABILITY_GRANT_POLICY", '{"rules": [{"package": "FS"}]}')
        with pytest.raises(ValueError, match="授权策略无效"):
            SubjectConfig.from_env()
