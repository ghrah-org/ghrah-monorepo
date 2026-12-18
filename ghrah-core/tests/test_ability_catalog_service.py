"""核验能力目录服务的分页、投影与重载语义，以及旧运行态适配器的边界转换。"""

import pytest
from ghrah.ability.records import ToolRef
from ghrah.errors import CoreError
from ghrah_core.adapters.ability import AbilityCatalogAdapter
from ghrah_core.entity import ActionOutcome
from ghrah_core.service.ability import CatalogService


def _ref(index: int) -> dict[str, str]:
    """构造第 index 个成员引用。"""
    return {"package": "pkg", "version": "1.0.0", "member": f"op_{index}"}


class _Catalog:
    """记录端口调用并按需返回分页数据。"""

    def __init__(self) -> None:
        """初始化固定成员与重载响应。"""
        self.calls: list[tuple] = []
        self.rows = [(_ref(index), f"d{index}" * 200) for index in range(21)]
        self.profile_result = {"problem": "READY", "verify": {"package_digest": "sha256:abc"}}

    def member_page(self, after, limit):
        """记录分页请求。"""
        self.calls.append(("page", after, limit))
        return self.rows if after is None else self.rows[-1:]

    def template_candidate(self, ref):
        """仅偶数成员可作模板候选。"""
        self.calls.append(("candidate", ref))
        return {"bindable": True} if int(ref["member"].split("_")[1]) % 2 == 0 else None

    def groups(self):
        """返回固定分组。"""
        return {"groups": []}

    def member(self, ref):
        """返回固定成员说明。"""
        return {"ref": ref}

    def profile(self, package, version):
        """返回固定版本说明。"""
        return self.profile_result

    def reload(self, ref):
        """记录重载请求并返回固定结果。"""
        self.calls.append(("reload", ref))
        return True, self.profile_result


def test_catalog_list_projects_only_candidates_and_truncates_description() -> None:
    """列表只展示候选成员，说明截断到 320 字，并以第 20 行作为下一页游标。"""
    port = _Catalog()
    outcome = CatalogService(port).catalog_list()

    assert outcome.effect == "NO_EFFECT"
    assert len(outcome.value["items"]) == 10
    assert outcome.value["next_cursor"] == _ref(19)
    assert all(len(item["description"]) == 320 for item in outcome.value["items"])
    assert all(item["bindable"] for item in outcome.value["items"])
    assert port.calls[0] == ("page", None, 21)
    assert port.calls[1] == ("candidate", _ref(0))
    assert port.calls[2] == ("candidate", _ref(1))
    assert port.calls[-1] == ("candidate", _ref(19))


def test_catalog_list_without_extra_row_has_no_next_cursor() -> None:
    """恰好一页时 cursor 为空。"""
    port = _Catalog()
    port.rows = port.rows[:20]
    outcome = CatalogService(port).catalog_list(cursor=_ref(3))
    assert outcome.value["next_cursor"] is None
    assert port.calls[0][1] == _ref(3)


def test_catalog_rejects_malformed_ref_and_incomplete_reload_pair() -> None:
    """目录参数形状与重载配对不合法时在服务入口失败。"""
    service = CatalogService(_Catalog())
    with pytest.raises(CoreError) as cursor:
        service.catalog_list(cursor={"package": "pkg", "version": "1.0.0"})
    assert cursor.value.code == "INVALID_ARGUMENT"
    with pytest.raises(CoreError) as member:
        service.catalog_member(ref={"package": "pkg", "version": "1.0.0", "member": 1})
    assert member.value.code == "INVALID_ARGUMENT"
    with pytest.raises(CoreError) as reload:
        service.catalog_reload(package="pkg")
    assert reload.value.code == "INVALID_ARGUMENT"


def test_catalog_reload_returns_profile_state_and_effect() -> None:
    """单版本重载返回问题码与包摘要，并保留变化效果。"""
    port = _Catalog()
    outcome = CatalogService(port).catalog_reload(package="pkg", version="1.0.0")
    assert outcome == ActionOutcome(
        {
            "reloaded": True,
            "package": "pkg",
            "version": "1.0.0",
            "problem": "READY",
            "package_digest": "sha256:abc",
        },
        "EFFECT_OCCURRED",
    )
    assert port.calls == [("reload", {"package": "pkg", "version": "1.0.0", "member": "profile"})]


def test_catalog_adapter_translates_refs_and_missing_profile() -> None:
    """旧运行态适配器把 ToolRef 转为字典，并把 NOT_FOUND 收敛成目录状态。"""
    ref = ToolRef("pkg", "1.0.0", "op")

    class Index:
        """记录收到的 ToolRef 游标。"""

        def member_page(self, after, limit):
            """返回引用对象。"""
            assert after == ref and limit == 21
            return [(ref, "desc")]

    class Library:
        """校验收到的是 ToolRef，并让单版本说明缺失。"""

        def template_candidate(self, value):
            """返回可展示候选。"""
            assert value == ref
            return {"bindable": True}

        def profile(self, package, version):
            """模拟版本不存在。"""
            raise CoreError("NOT_FOUND", "版本不存在")

        def reload(self, *, refresh_connections: bool) -> bool:
            """表示目录没有变化。"""
            assert refresh_connections is True
            return False

    adapter = AbilityCatalogAdapter(Index(), Library())
    assert adapter.member_page(_ref(0) | {"member": "op"}, 21) == [
        ({"package": "pkg", "version": "1.0.0", "member": "op"}, "desc")
    ]
    assert adapter.template_candidate(_ref(0) | {"member": "op"}) == {"bindable": True}
    assert adapter.reload(_ref(0)) == (False, {"problem": "NOT_FOUND", "verify": None})
