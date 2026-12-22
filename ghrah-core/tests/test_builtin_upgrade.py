"""同版内置能力在源码重排前后的资源身份和原有授权。"""

import sqlite3
from contextlib import closing
from pathlib import Path
from runpy import run_path
from shutil import copytree

import pytest
from ghrah.builtin_abilities import BUILTIN_ROOT, core_tools
from ghrah.legacy.ability.package import sources
from ghrah.legacy.ability.package.library import AbilityLibrary
from ghrah.legacy.ability.records import ToolRef
from ghrah.legacy.agents.entity.directory import AgentTemplate
from ghrah.legacy.agents.service.turn_signal import TurnSignal
from ghrah.legacy.communication.submission import Submission
from ghrah.legacy.core import open_core

# 从清单与宿主实现分开存放时的内置包取得，不能用当前包计算预期值。
DIGESTS = {
    (
        "ghrah.ability-builder",
        "0.1.1",
    ): "sha256:f63df3e27cef14b594f7bb6732c64cf1dcddb62a2f4fe89a9699755505c56529",
    (
        "ghrah.cluster",
        "0.1.0",
    ): "sha256:ad5e58624fb5ec555befbfbf81fb7ea69ea36ba2a6aa42ea426f3e3123f08431",
    (
        "ghrah.core",
        "0.1.0",
    ): "sha256:11e9fe4d9e3b0d088a8a9c0e08e96d3301e79205d6960a0d30175d633df1f657",
    (
        "ghrah.core",
        "0.2.0",
    ): "sha256:e812a1954f16be7197cab51fb0e758a52fce592942d55cf6965617510acd2b94",
    (
        "ghrah.core",
        "0.3.0",
    ): "sha256:56de25b0cfb5ac505493a6aa682a7a1c2a583f92258033812306c4ee6b7af8c4",
    (
        "ghrah.core",
        "0.4.0",
    ): "sha256:5dec3acd6489512e9513f85bdc1096c8de837787099f4819e14ca7812ae3e085",
    (
        "ghrah.core",
        "0.5.0",
    ): "sha256:2b72ad77a369d2bd28c8a35869c1ee6128936005ef7408a650839b7e171f7e44",
    (
        "ghrah.human_input",
        "0.1.0",
    ): "sha256:e0a92b9d3a594e4675c70eaef81bc282122093c80aef2755fd3c6074de9d1b92",
    (
        "ghrah.project_message",
        "0.2.0",
    ): "sha256:052598055ee4c4c67529df87a823955f2fb4f4a99c7d588f8eee097ab5f90640",
    (
        "ghrah.skill",
        "0.1.0",
    ): "sha256:4c3a8d396c6e2d065c4cfede170710adc04c3c00fc3d30b4844ea1bf3183d08c",
}
DIALOGUE = ToolRef("ghrah.core", "0.1.0", "conversation")


class _Model:
    supports_conversation = True

    async def step(self, inputs, tools):
        return "完成"


def _seed(path: Path) -> str:
    with (
        open_core(path, templates=(AgentTemplate("worker"),)) as core,
        closing(AbilityLibrary(core, None, core_tools)),
    ):
        agent = core.agents.create("助手", "worker").agent_id
        core.abilities.grant(agent, DIALOGUE)
        core.messages.accept_external(
            "viewer", core.messages.default_target(agent), Submission("queued", "你好")
        )
    with closing(sqlite3.connect(path)) as db, db:
        for identity, digest in DIGESTS.items():
            assert (
                db.execute(
                    "UPDATE ability_packages SET definition_digest=? WHERE package=? AND version=?",
                    (digest, *identity),
                ).rowcount
                == 1
            )
    return agent


async def test_same_schema_upgrade_keeps_original_grant_and_pending_delivery(tmp_path):
    path = tmp_path / "core.db"
    agent = _seed(path)
    for instance in ("restart", "again"):
        with open_core(path) as core, closing(AbilityLibrary(core, None, core_tools)) as library:
            for identity, expected in DIGESTS.items():
                row = library._rows[identity]
                assert row.digest == expected and row.problem is None
                assert core.abilities.catalog.version_digest(*identity) == expected
            run = core.agents.attach_run(agent, instance)
            assert core.abilities.allows_conversation(run)
            if instance == "restart":
                result = await core.run_claim(core.claim_next(run, 1), _Model(), TurnSignal())
                assert result.delivery.state == "completed"
            assert core.claim_next(run, 1) is None
            core.agents.detach_run(run)


@pytest.mark.parametrize("change", ["unknown_digest", "member"])
def test_upgrade_does_not_overwrite_conflicting_catalog_entries(tmp_path, change):
    path = tmp_path / "core.db"
    _seed(path)
    with closing(sqlite3.connect(path)) as db, db:
        if change == "unknown_digest":
            db.execute(
                "UPDATE ability_packages SET definition_digest=? "
                "WHERE package='ghrah.core' AND version='0.1.0'",
                ("sha256:" + "0" * 64,),
            )
        else:
            db.execute(
                "UPDATE ability_members SET description='其他定义' "
                "WHERE package='ghrah.core' AND version='0.1.0' AND member='conversation'"
            )
    with open_core(path) as core, closing(AbilityLibrary(core, None, core_tools)) as library:
        assert library._rows["ghrah.core", "0.1.0"].problem == "definition_changed"
        assert not core.abilities.conversation_available(DIALOGUE)


def test_builtin_identity_tracks_skill_content_but_not_host_code(tmp_path, monkeypatch):
    root = tmp_path / "builtin"
    package = copytree(BUILTIN_ROOT / "ability_builder", root / "ability_builder")
    monkeypatch.setattr(sources, "BUILTIN_ROOT", root)
    expected = DIGESTS["ghrah.ability-builder", "0.1.1"]
    (package / "__init__.py").write_text("# 宿主实现\n", encoding="utf-8", newline="\n")
    assert sources.capture_packages(None)[1][0].digest == expected
    next(package.rglob("SKILL.md")).write_bytes(b"changed\n")
    assert sources.capture_packages(None)[1][0].digest != expected


def test_declared_python_scripts_remain_part_of_builtin_identity(tmp_path, monkeypatch):
    fixture = run_path(str(Path(__file__).parent / "fixtures/install_ability.py"))
    package = fixture["install_fixture"](tmp_path, "1.0.0", with_scripts=True)
    monkeypatch.setattr(sources, "BUILTIN_ROOT", package.parent)
    before = sources.capture_packages(None)[1][0]
    script = "skills/report-guide/scripts/render.py"
    assert script in before.files
    assert "skills/report-guide/assets/example.md" in before.files
    assert "skills/report-guide/references/example.md" in before.files
    (package / script).write_bytes(b"print('changed')\n")
    after = sources.capture_packages(None)[1][0]
    assert before.digest != after.digest
    (package / script).unlink()
    with pytest.raises(ValueError, match="未登记"):
        sources.capture_packages(None)
