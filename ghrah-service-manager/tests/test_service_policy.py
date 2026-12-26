# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""实例策略的事务、身份边界和候选图校验。"""

import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from fixture_manifest import SOURCE_KERNEL
from ghrah_service_manager.manifest import Distribution, ProjectAgentPolicy, Service
from ghrah_service_manager.service_policy import DATABASE, open_policy, preflight


@pytest.fixture
def distribution(tmp_path):
    def service(definition, *deps):
        return Service(None, deps, [], (), ("test-component", definition))

    services = {
        "names": service("names"),
        "app": service("app", "names"),
        "worker": service("worker", "app"),
        "project-agent": service("project-agent", "app"),
    }
    project_agents = ProjectAgentPolicy("app", "project-agent", tmp_path)
    return Distribution(
        "test",
        ("names", "app"),
        services,
        {},
        project_agents,
        "names",
        tmp_path / "init",
        kernel=SOURCE_KERNEL,
    )


def test_policy_retains_explicit_defaults_and_scopes_by_identity(distribution, caplog, tmp_path):
    preflight(distribution)
    assert not distribution.policy_dir.exists()
    with open_policy(distribution) as policy:
        assert policy.status("worker") == (False, "manifest")
        assert policy.set_enabled("worker", False)
        assert not policy.set_enabled("worker", False)
        assert policy.status("worker") == (False, "override")
        with pytest.raises(ValueError, match="已有运行实例"), open_policy(distribution):
            pytest.fail("同一目录被两个实例持有")
        with open_policy(replace(distribution, policy_dir=tmp_path / "other")) as other:
            assert other.status("worker") == (False, "manifest")
    next_release = replace(distribution, initial=("names", "app", "worker"))
    with open_policy(next_release) as policy:
        assert policy.initial == ("names", "app")
    other_definition = replace(
        distribution.services["worker"], definition=("test-component", "next")
    )
    next_release = replace(
        next_release, services=distribution.services | {"worker": other_definition}
    )
    with open_policy(next_release) as policy:
        assert policy.status("worker") == (True, "manifest")
    assert "无匹配服务身份" in caplog.text
    with open_policy(distribution) as policy:
        assert policy.status("worker") == (False, "override")


def test_policy_rejects_inconsistent_graph_and_failed_commit(distribution):
    with open_policy(distribution) as policy:
        for key in ("names", "app"):
            with pytest.raises(ValueError, match="必需的引导服务"):
                policy.set_enabled(key, False)
        with pytest.raises(ValueError, match="未知普通服务"):
            policy.set_enabled("project-agent", True)
        assert policy.set_enabled("worker", True)
        assert policy.initial == ("names", "app", "worker")
        with closing(sqlite3.connect(distribution.policy_dir / DATABASE, autocommit=True)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                # 立即-失败的只读连接和写事务冲突应保持已发布策略。
                policy._db.execute("PRAGMA busy_timeout = 0")
                with pytest.raises(ValueError, match="无法提交开机策略"):
                    policy.set_enabled("worker", False)
                assert policy.status("worker") == (True, "override")
            finally:
                db.execute("ROLLBACK")
    with open_policy(distribution) as policy:
        assert policy.status("worker") == (True, "override")
    original = distribution.policy_dir / DATABASE
    candidate = replace(
        distribution,
        services=distribution.services
        | {
            "support": replace(distribution.services["app"], definition=("support", "other")),
            "worker": replace(distribution.services["worker"], dependencies=("app", "support")),
        },
    )
    content = original.read_bytes()
    with pytest.raises(ValueError, match="worker 开机缺少硬依赖：support"):
        preflight(candidate)
    assert original.read_bytes() == content


def test_preflight_reports_corruption_and_unknown_versions(distribution):
    path = distribution.policy_dir / DATABASE
    path.parent.mkdir()
    path.write_bytes(b"damaged")
    with pytest.raises(ValueError, match="无法读取开机策略库"):
        preflight(distribution)
    path.unlink()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version = 17")
    with pytest.raises(ValueError, match="需要 Schema 1"):
        preflight(distribution)


def test_check_reads_only_declared_agent_database(distribution, monkeypatch, tmp_path, capsys):
    import sys

    from ghrah_service_manager import __main__
    from ghrah_service_manager.agent_intents import FILE

    directory = tmp_path / "agents"
    policy = replace(distribution.project_agents, data_dir=directory)
    plan = replace(distribution, project_agents=policy, policy_dir=None)
    monkeypatch.setattr(__main__, "load_runtime_plan", lambda *args, **kwargs: plan)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "init",
            "--runtime-plan",
            ".",
            "--data-root",
            ".",
            "--instance-root",
            ".",
            "--check",
        ],
    )
    assert __main__.main() == 0
    assert not directory.exists()
    directory.mkdir()
    path = directory / FILE
    path.write_bytes(b"broken SQLite database")
    with pytest.raises(SystemExit) as error:
        __main__.main()
    assert error.value.code == 1 and "运行意图库" in capsys.readouterr().err
    assert list(directory.iterdir()) == [path]
    plan = replace(plan, project_agents=None)
    assert __main__.main() == 0
