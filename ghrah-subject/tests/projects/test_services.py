"""同一组项目行为分别通过内存替身与主库适配器验证。"""

from collections.abc import Iterator
from pathlib import Path
from threading import Lock

import pytest
from ghrah_subject.projects.commands import ProjectCommands
from ghrah_subject.projects.models import Project
from ghrah_subject.projects.ports import Decision
from ghrah_subject.projects.queries import ProjectQueries
from ghrah_subject.projects.sqlite import SQLiteProjectReader, SQLiteProjectWriter
from ghrah_subject.results import SubjectError, Write
from ghrah_subject.storage import open_database


class MemoryProjects:
    """供行为测试使用的原子内存实现，回执引用首次的不可变记录。"""

    def __init__(self) -> None:
        self.records: dict[str, Project] = {}
        self.receipts: dict[tuple[str, str], Project] = {}
        self._lock = Lock()

    def read(self, project_id: str) -> Project:
        """读取当前项目。"""
        if project_id not in self.records:
            raise SubjectError("NOT_FOUND", "项目不存在")
        return self.records[project_id]

    def scan(self, after: str, count: int, include_archived: bool) -> list[Project]:
        """按标识筛选有序候选项。"""
        return [
            record
            for key, record in sorted(self.records.items())
            if key > after and (include_archived or not record.archived)
        ][:count]

    def other_ids(self, project_id: str) -> tuple[str, ...]:
        """列举其余项目。"""
        return tuple(key for key in self.records if key != project_id)

    def create_once(
        self, principal: str, request_id: str, candidate: Project
    ) -> tuple[Project, bool]:
        """在一次临界区内登记当前项目与原始回执。"""
        with self._lock:
            key = principal, request_id
            prior = self.receipts.get(key)
            if prior is not None:
                if (prior.name, prior.description) != (candidate.name, candidate.description):
                    raise SubjectError("IDEMPOTENCY_CONFLICT", "请求编号已用于不同输入")
                return prior, False
            self.records[candidate.project_id] = self.receipts[key] = candidate
            return candidate, True

    def change(self, project_id: str, decide: Decision) -> tuple[Project, bool]:
        """对当前项目决策，失败时不替换记录。"""
        with self._lock:
            prior = self.read(project_id)
            result = decide(prior)
            self.records[project_id] = result
            return result, result != prior


type Services = tuple[ProjectQueries, ProjectCommands]


@pytest.fixture(params=["memory", "sqlite"])
def services(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Services]:
    """仅在装配处选择存储实现。"""
    if request.param == "memory":
        memory = MemoryProjects()
        yield ProjectQueries(memory), ProjectCommands(memory)
    else:
        with open_database(tmp_path / "subject.db") as db:
            yield ProjectQueries(SQLiteProjectReader(db)), ProjectCommands(SQLiteProjectWriter(db))


def test_creation_replay_is_independent_of_current_state(services: Services) -> None:
    """按规范化输入识别重放，回执和实时查询各自独立。"""
    queries, commands = services
    args = {"request_id": "r", "name": "甲", "description": "描述"}
    first = commands.create("user", request_id="r", name=" 甲 ", description="描述 ")
    assert first.changed
    pid = first.value["project_id"]
    first.value["name"] = "篡改调用方副本"
    archived = commands.archive(project_id=pid, expected_revision=0)
    replay = commands.create("user", **args)
    assert not replay.changed
    assert replay.value == {**archived.value, "archived": False, "revision": 0}
    assert replay.value["name"] == "甲"
    assert queries.get(project_id=pid) == archived.value
    assert queries.list()["items"] == []
    with pytest.raises(SubjectError) as error:
        commands.create("user", **(args | {"description": "冲突"}))
    assert error.value.code == "IDEMPOTENCY_CONFLICT"
    other = commands.create("other", **args)
    assert other.changed and other.value["project_id"] != pid
    assert queries.list()["items"] == [other.value]


def test_edits_check_policy_archive_and_revision(services: Services) -> None:
    """编辑先核对归档，再核对修订，重复内容不产生新修订。"""
    queries, commands = services
    initial = commands.create("user", request_id="r", name="甲").value
    pid = initial["project_id"]
    args = {"project_id": pid, "name": "乙", "description": ""}
    edited = commands.update(**args, expected_revision=0, on_restart="pause")
    assert edited == Write({**initial, "name": "乙", "on_restart": "pause", "revision": 1}, True)
    for policy in ({}, {"on_restart": None}):
        assert commands.update(**args, expected_revision=1, **policy) == Write(edited.value, False)
    with pytest.raises(SubjectError) as stale:
        commands.update(**args, expected_revision=0)
    assert stale.value.code == "REVISION_CONFLICT"
    archived = commands.archive(project_id=pid, expected_revision=1)
    assert commands.archive(project_id=pid, expected_revision=2) == Write(archived.value, False)
    assert queries.status(pid) == {"archived": True, "on_restart": "pause"}
    with pytest.raises(SubjectError) as blocked:
        commands.update(**args, expected_revision=0)
    assert blocked.value.code == "PROJECT_ARCHIVED"
    with pytest.raises(SubjectError) as invalid:
        commands.update(**args, expected_revision=0, on_restart="invalid")
    assert invalid.value.code == "INVALID_ARGUMENT"
    with pytest.raises(SubjectError) as readonly:
        queries.status(pid, writable=True)
    assert readonly.value.code == "PROJECT_ARCHIVED"
    assert commands.restore(project_id=pid, expected_revision=2) == Write(
        {**edited.value, "revision": 3}, True
    )
    assert not commands.restore(project_id=pid, expected_revision=3).changed


def test_paging_and_unfiltered_project_ids(services: Services) -> None:
    """公开页遵守字节预算，隔离检查完整列举分页之外与已归档项目。"""
    queries, commands = services
    ids = sorted(
        commands.create(
            "user", request_id=str(i), name="甲", description="a" + "\n" * 1598 + "x"
        ).value["project_id"]
        for i in range(24)
    )
    commands.archive(project_id=ids[-1], expected_revision=0)
    first = queries.list()
    assert 0 < len(first["items"]) < 20
    page = first
    seen = []
    while True:
        seen.extend(item["project_id"] for item in page["items"])
        assert seen == ids[: len(seen)]
        if page["next_cursor"] is None:
            break
        assert page["next_cursor"] == page["items"][-1]["project_id"]
        page = queries.list(cursor=page["next_cursor"])
    assert seen == ids[:-1]
    assert set(queries.other_ids(ids[0])) == set(ids[1:])


def test_input_errors_do_not_change_state(services: Services) -> None:
    """输入错误、缺失项目和错误的修订类型不留下修改。"""
    queries, commands = services
    for name in ("  ", "甲" * 54, "x\0y"):
        with pytest.raises(SubjectError) as invalid:
            commands.create("user", request_id="r", name=name)
        assert invalid.value.code == "INVALID_ARGUMENT"
    with pytest.raises(SubjectError) as missing:
        commands.restore(project_id="a" * 32, expected_revision=0)
    assert missing.value.code == "NOT_FOUND"
    initial = commands.create("user", request_id="r", name="甲").value
    with pytest.raises(SubjectError) as error:
        commands.archive(project_id=initial["project_id"], expected_revision=False)
    assert error.value.code == "INVALID_ARGUMENT"
    assert queries.list() == {"items": [initial], "next_cursor": None}
