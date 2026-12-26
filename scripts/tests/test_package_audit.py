# SPDX-License-Identifier: Apache-2.0
"""使用已留存的交付与登记记录，确认逐字段差异不能被计数掩盖。"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "check_component_manifests.py"


@unittest.skipUnless(
    os.getenv("GHRAH_PACKAGE_BATCH") and os.getenv("GHRAH_PREVIOUS_RELEASES"),
    "需提供已复装的六版批次与迁移前的交付目录",
)
class AuditTests(unittest.TestCase):
    """对照检查只读，变更限于各用例自己的副本。"""

    def setUp(self) -> None:
        """复制旧计划和回执，保持两代制品不变。"""
        self.batch = Path(os.environ["GHRAH_PACKAGE_BATCH"])
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        work = Path(temp.name)
        self.before = work / "old"
        self.observed = work / "observed"
        shutil.copytree(os.environ["GHRAH_PREVIOUS_RELEASES"], self.before)
        for evidence in (self.batch / "observed").glob("*/observed.json"):
            target = self.observed / evidence.parent.name
            target.mkdir(parents=True)
            shutil.copyfile(evidence, target / evidence.name)

    def _check(self, expected=None):
        result = subprocess.run(
            [
                os.environ.get("GHRAH_MANIFEST_PYTHON", sys.executable),
                SCRIPT,
                "--package-batch",
                self.batch,
                "--previous-releases",
                self.before,
                "--observed",
                self.observed,
            ],
            capture_output=True,
            text=True,
        )
        self.assertNotIn("Traceback", result.stderr)
        if expected:
            self.assertEqual(result.returncode, 1)
            self.assertIn(expected, result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_reference(self) -> None:
        """完整证据可独立回读。"""
        self._check()

    def test_static_packages(self) -> None:
        """归档不携带旧派生目录脚本，测试计数器没有进入正式选择。"""
        program = """
import sys
from pathlib import Path
from mei.index import Index
catalog = Index.load(Path(sys.argv[1]))
for entry in catalog.entries:
    package = catalog.inspect(entry)["package"]
    assert package["id"] != "lab-counter" and not package["hooks"], package["id"]
"""
        subprocess.run(
            [
                os.environ.get("GHRAH_MANIFEST_PYTHON", sys.executable),
                "-I",
                "-c",
                program,
                self.batch / "index",
            ],
            check=True,
        )

    def test_plan_drift(self) -> None:
        """实例数量不变，授权、模块、设置或模板变化仍需拒绝。"""
        path = next(
            p
            for p in self.before.glob("*/runtime-plan.json")
            if json.loads(p.read_bytes())["id"] == "ghrah"
        )
        original = path.read_bytes()
        for field in ("access", "entry", "settings", "templates"):
            with self.subTest(field=field):
                plan = json.loads(original)
                service = plan["services"]["observer"]
                if field == "access":
                    plan["access"][0]["actions"][0] = "other"
                elif field == "entry":
                    service["entry"]["module"] = "other"
                elif field == "settings":
                    service["settings"]["port"] += 1
                else:
                    plan["templates"].clear()
                path.write_text(json.dumps(plan))
                self._check(field)

    def test_missing_registration(self) -> None:
        """登记摘要不变也不能接受没有实际域回执的服务。"""
        path = self.observed / "core-minimal/observed.json"
        data = json.loads(path.read_bytes())
        del data["core-minimal"]["services"]["minimal-agent"]
        path.write_text(json.dumps(data))
        self._check("registrations.services")

    def test_http_content(self) -> None:
        """主题也属于已验证的 HTTP 交付。"""
        path = self.observed / "ghrah/observed.json"
        data = json.loads(path.read_bytes())
        data["ghrah"]["http"]["/shell/theme.css"] = "0" * 64
        path.write_text(json.dumps(data))
        self._check("已发布资源")


@unittest.skipUnless(
    os.getenv("GHRAH_PACKAGE_BATCH") and os.getenv("GHRAH_NATIVE_BATCH"),
    "需要两批只读的 Python 与 Rust 六版验收目录",
)
class KernelComparisonTests(unittest.TestCase):
    """在已核验的两份计划上只改变单个字段，确认差异不会被归一化抹去。"""

    def test_kernel_difference_whitelist(self) -> None:
        """分别拒绝授权、未知字段、模板、配置、SDK、额外资源和引导入口漂移。"""
        subprocess.run(
            [
                os.environ.get("GHRAH_MANIFEST_PYTHON", sys.executable),
                "-B",
                "-c",
                """
import json,os,tomllib
from copy import deepcopy
from pathlib import Path
from package_audit import _compare_kernel_plans
def read(batch):
    root = batch/"instances/ghrah/current"
    plan = json.loads((root/"runtime-plan.json").read_bytes())
    return plan, tomllib.loads((batch/"releases/ghrah/packages.toml").read_text())
before,layout = read(Path(os.environ["GHRAH_PACKAGE_BATCH"]))
batch = Path(os.environ["GHRAH_NATIVE_BATCH"])
after,native = read(batch)
_compare_kernel_plans(before,after,layout,native)
for field in ("access","future","templates","settings","wheel","resource","kernel","pin","layout"):
    plan, target = deepcopy(after),deepcopy(native)
    if field == "access": plan["access"][0]["actions"].pop()
    if field == "future": plan["assembly"]["extra"] = 1
    if field == "templates": plan["templates"].clear()
    if field == "settings": plan["services"]["subject"]["settings"]["room_chat"] = False
    if field == "wheel": plan["wheels"]["ghrah-kernel"] = "other.whl"
    if field == "resource": plan["assembly"]["inputs"]["resources"]["shell"]["members"].pop()
    if field == "kernel": plan["system"]["kernel"] = before["system"]["kernel"]
    if field == "pin": plan["assembly"]["lock"]["members"][0]["sha256"] = "0"*64
    if field == "layout": target["boot"]["enabled"].pop()
    try:
        _compare_kernel_plans(before,plan,layout,target)
    except ValueError:
        continue
    raise AssertionError(field)
""",
            ],
            cwd=SCRIPT.parent,
            check=True,
        )
