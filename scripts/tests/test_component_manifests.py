# SPDX-License-Identifier: Apache-2.0
"""用临时 Git 仓与可校验的最小制品检查正式清单，测试进程不启动服务。"""

import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

SCRIPT = Path(__file__).resolve().parents[1] / "check_component_manifests.py"
PYTHON = os.environ.get("GHRAH_MANIFEST_PYTHON", sys.executable)
SAMPLE = """kind = "service"
schema = 1
id = "minimal-agent"
provider = "minimal-agent"
service_kind = "bootstrap"
entry = {type = "python-module", artifact = "wheel", module = "demo"}
schemes.lifecycle = {contract = "ghrah.service-lifecycle/v1", actions = ["ready"]}
[dependencies.core]
component = "ghrah-core"
definition = "core-abilities"
"""
ASSETS = """kind = "component"
schema = 3
id = "static-web"
version = "1.0.0"
[artifacts.assets]
kind = "assets"
format = "web-assets"
path = "web"
"""
NATIVE = """kind = "component"
schema = 3
id = "native"
version = "1.0.0"
[tasks.compile]
backend = "command"
phase = "build"
argv = ["never-run", "compile"]
[artifacts.bin]
kind = "executable"
task = "compile"
path = "worker"
target = "linux-x86_64"
abi = "gnu"
[artifacts.spec]
kind = "assets"
format = "ghrah-service"
path = "worker.toml"
"""
WORKER = """kind = "service"
schema = 1
id = "worker"
provider = "worker"
service_kind = "worker"
entry = {type = "executable", artifact = "bin"}
schemes.tools = {contract = "demo.tools/v1", actions = ["run"]}
"""


def _write(root, name, text):
    file = root / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    return file


def _commit(root):
    def git(*cmd):
        return subprocess.check_output(
            [
                "git",
                "-c",
                "user.name=Tests",
                "-c",
                "user.email=tests@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "core.autocrlf=false",
                *cmd,
            ],
            cwd=root,
            text=True,
        ).strip()

    git("init", "-q")
    git("add", "-f", ".")
    git("commit", "-qm", "fixture")
    return git("rev-parse", "HEAD")


def _component(root, name, files, definitions):
    module = name.replace("-", "_")
    info = f"{module}-1.0.0.dist-info"
    filename = f"{module}-1.0.0-py3-none-any.whl"
    files = {
        **dict.fromkeys(files, b""),
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0.0\n".encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    lines = []
    with ZipFile(root / filename, "w") as z:
        for path, content in files.items():
            z.writestr(path, content)
            digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
            lines.append(f"{path},sha256={digest},{len(content)}")
        z.writestr(f"{info}/RECORD", "\n".join(lines + [f"{info}/RECORD,,"]))
    text = f'''kind = "component"
schema = 3
id = "{name}"
version = "1.0.0"
artifacts.wheel = {{kind="package", format="wheel", path="{filename}"}}
'''
    for key, (sid, content) in definitions.items():
        _write(root, f"services/{sid}.toml", content)
        text += (
            f'artifacts.{key} = {{kind="assets",format="ghrah-service",'
            f'path="services/{sid}.toml"}}\n'
        )
    return _write(root, "component.toml" if name == "ghrah-minimal-agent" else f"{name}.toml", text)


class InventoryTests(unittest.TestCase):
    """未安装构建工具时仍可检查跟踪范围和清单分类。"""

    def test_stdlib_inventory(self) -> None:
        """用禁用第三方包的解释器检查 Git 跟踪边界。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "component.toml", ASSETS)
            _write(root, "tests/worker.toml", WORKER)
            _commit(root)
            _write(root, "untracked.toml", "invalid")
            out = root / "out.json"
            subprocess.run(
                [sys.executable, "-S", SCRIPT, "--repo", root, "--inventory-only", "--report", out],
                check=True,
            )
            files = json.loads(out.read_bytes())["files"]
            self.assertEqual(files["component"], ["component.toml"])
            self.assertEqual(files["fixtures"], [{"kind": "service", "path": "tests/worker.toml"}])


@unittest.skipUnless(
    "GHRAH_MANIFEST_PYTHON" in os.environ
    or (importlib.util.find_spec("mei") and importlib.util.find_spec("ghrah_toolchain")),
    "请设置 GHRAH_MANIFEST_PYTHON 指向已安装 mei 和 ghrah-toolchain 的解释器",
)
class ManifestTests(unittest.TestCase):
    """命令行对照校验使用已安装工具的解释器，运行时包无需导入 mei。"""

    def setUp(self) -> None:
        """隔离工作仓、外仓与输出目录。"""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.report = self.base / "report.json"

    def _check(self, *args, error=None):
        result = subprocess.run(
            [PYTHON, SCRIPT, "--repo", self.repo, "--report", self.report, *args],
            text=True,
            capture_output=True,
            encoding="utf-8",
        )
        self.assertNotIn("Traceback", result.stderr)
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(self.report.read_text(encoding="utf-8"))

    def test_package_migration_requires_complete_evidence(self) -> None:
        """旧模式不能替代真机回执，漏掉整版也必须失败。"""
        self._check("--package-batch", self.base, error="--previous-releases")
        args = (
            "--package-batch",
            self.base,
            "--previous-releases",
            self.base,
            "--observed",
            self.base,
        )
        self._check(*args, error="缺少旧版对照")
        _write(self.base, "old/runtime-plan.json", '{"id":"tiny"}')
        self._check(*args, error="对照发行版集合")
        for folder in ("one", "two"):
            _write(self.repo, f"examples/{folder}/packages.toml", 'id="tiny"')
        self._check(*args, error="发行版身份重复")

    def _external(self):
        ext = self.base / "other"
        ext.mkdir()
        _component(ext, "ghrah-minimal-agent", ["demo.py"], {"spec": ("minimal-agent", SAMPLE)})
        sha = _commit(ext)
        _component(self.repo, "ghrah-service-manager", ["ghrah_service_manager/__main__.py"], {})
        _component(
            self.repo,
            "ghrah-kernel",
            ["ghrah_kernel/__main__.py", "ghrah_kernel/integration/entry.py"],
            {
                "ns": (
                    "names",
                    """kind="service"
schema=1
id="names"
provider="namespace"
service_kind="namespace"
entry={type="python-module",artifact="wheel",module="ghrah_kernel.integration.entry"}
schemes.ns={contract="ghrah.namespace/v1",actions=["bind","unbind","inspect"]}
""",
                )
            },
        )
        _component(
            self.repo,
            "ghrah-core",
            ["core.py"],
            {
                "main": (
                    "core-abilities",
                    """kind="service"
schema=1
id="core-abilities"
provider="core"
service_kind="core"
entry={type="python-module",artifact="wheel",module="core"}
schemes.agent={contract="demo.agent/v1",actions=["create"]}
""",
                )
            },
        )
        self.url = ext.as_uri()
        self.mapping = f"{self.url}={ext}"
        self.sha = sha
        self.dist = _write(
            self.repo,
            "demo.toml",
            f'''kind="distribution"
schema=3
id="core-minimal"
version="1.0.0"
[components]
ghrah-kernel.manifest="ghrah-kernel.toml"
ghrah-service-manager.manifest="ghrah-service-manager.toml"
ghrah-core.manifest="ghrah-core.toml"
ghrah-minimal-agent={{manifest="component.toml",git={{url="{self.url}",commit="{sha}"}}}}
[system]
kernel={{component="ghrah-kernel",artifact="wheel"}}
names="names"
[boot]
enabled=["names","core","start"]
[services]
names={{component="ghrah-kernel",definition="ns"}}
core={{component="ghrah-core",definition="main"}}
start={{component="ghrah-minimal-agent",definition="spec",dependencies={{core="core"}}}}
again={{component="ghrah-minimal-agent",definition="spec",dependencies={{core="core"}}}}
[[access]]
subject="start"
resource="core"
actions=["create"]
reason="引导"
''',
        )
        _commit(self.repo)
        return ext

    def test_inventory_distinguishes_assets_legacy_and_untracked(self) -> None:
        """纯资源组件不提供服务，旧清单、夹具和未跟踪文件分开处理。"""
        _write(self.repo, "web/descriptor.toml", ASSETS)
        _write(self.repo, "old.toml", 'id="static-web"\nschema=1\n[build]')
        _write(self.repo, "tests/fixture.toml", ASSETS)
        _commit(self.repo)
        _write(self.repo, "unused.toml", ASSETS)
        files = self._check("--inventory-only")["files"]
        self.assertEqual(files["component"], ["web/descriptor.toml"])
        self.assertEqual(files["legacy_component"], ["old.toml"])
        self.assertEqual(len(files["fixtures"]), 1)
        local = self._check()["sources"]["local"]
        self.assertEqual(local["services"], {})
        self.assertTrue(local["components"]["static-web"]["resources_only"])

    def test_non_python_and_shared_entry_are_valid(self) -> None:
        """两个不同角色允许共用同一原生入口和类别。"""
        _write(self.repo, "worker.toml", WORKER)
        _write(
            self.repo,
            "second.toml",
            WORKER.replace('id = "worker"', 'id = "second"').replace(
                'provider = "worker"', 'provider = "reader"'
            ),
        )
        _write(
            self.repo,
            "native.toml",
            NATIVE
            + '\n[artifacts.reader]\nkind="assets"\nformat="ghrah-service"\npath="second.toml"',
        )
        _commit(self.repo)
        self.assertEqual(self._check()["technology"]["entries"], {"executable": 2})

    def test_node_declaration_does_not_imply_startup(self) -> None:
        """可声明的 Node 入口要单列装配限制。"""
        _write(self.repo, "worker.toml", WORKER.replace("executable", "node-script"))
        _write(
            self.repo,
            "component.toml",
            NATIVE.replace('kind = "executable"', 'kind = "assets"\nformat = "node-script"')
            .replace('target = "linux-x86_64"\nabi = "gnu"', "")
            .replace('"worker"', '"worker.mjs"'),
        )
        _commit(self.repo)
        tech = self._check()["technology"]
        self.assertEqual(tech["entries"], {"node-script": 1})
        self.assertEqual(
            tech["unsupported_runtime_entries"], [["local", "worker.toml", "node-script"]]
        )

    def test_adapter_options_are_reported_separately(self) -> None:
        """专用选项仍可追踪，不计入通用字段。"""
        component = (
            NATIVE.replace("schema = 3", "schema = 4")
            .replace('backend = "command"', 'backend.id = "command"\nbackend.schema = 1')
            .replace("argv =", "backend.options.argv =")
        )
        service = WORKER.replace("schema = 1", "schema = 2").replace(
            'type = "executable"',
            'loader.id="executable", loader.schema=1, loader.options.args=["run"]',
        )
        _write(self.repo, "native.toml", component)
        _write(self.repo, "worker.toml", service)
        _commit(self.repo)
        tech = self._check()["technology"]
        self.assertEqual(tech["specific_fields"], [])
        self.assertEqual(
            tech["adapter_options"],
            [
                ["local", "native.toml", "tasks.compile.backend.options.argv", "command", 1],
                ["local", "worker.toml", "entry.loader.options.args", "executable", 1],
            ],
        )

    def test_input_scope_and_backend_field(self) -> None:
        """记录构建区的工具专用选项，遗漏服务源码必须失败。"""
        _write(self.repo, "worker.toml", WORKER)
        _write(self.repo, "constraints.txt", "")
        raw = NATIVE + '\n[build]\nsource_inputs=["worker.toml"]\nuv_constraints="constraints.txt"'
        c = _write(self.repo, "native.toml", raw)
        _commit(self.repo)
        tech = self._check()["technology"]
        self.assertEqual(
            tech["shared_build_tool_fields"],
            [["local", "native.toml", "build.uv_constraints", "uv"]],
        )
        c.write_text(raw.replace('["worker.toml"]', '["constraints.txt"]'))
        self._check(error="未纳入 build.source_inputs")

    def test_duplicate_unselected_component(self) -> None:
        """发现未被选用的重复组件。"""
        _write(self.repo, "worker.toml", WORKER)
        for file in ("one.toml", "nested/two.toml"):
            _write(self.repo, file, NATIVE)
        _commit(self.repo)
        self._check(error="重复组件")

    def test_duplicate_ownership(self) -> None:
        """同一服务文件只能有一个交付者。"""
        _write(self.repo, "worker.toml", WORKER)
        _write(self.repo, "one.toml", NATIVE)
        _write(self.repo, "two.toml", NATIVE.replace('"native"', '"other"'))
        _commit(self.repo)
        self._check(error="重复交付")

    def test_duplicate_definition_id(self) -> None:
        """同一组件不能交付两份同名定义。"""
        for folder in ("a", "b"):
            _write(self.repo, folder + "/worker.toml", WORKER)
        _write(
            self.repo,
            "native.toml",
            NATIVE.replace('"worker.toml"', '"a/worker.toml"')
            + '\n[artifacts.copy]\nkind="assets"\nformat="ghrah-service"\npath="b/worker.toml"',
        )
        _commit(self.repo)
        self._check(error="重复定义")

    def test_orphan_and_bad_declarations(self) -> None:
        """拒绝孤立定义、非法名称、空动作以及错误入口和配置。"""
        file = _write(self.repo, "worker.toml", WORKER)
        _commit(self.repo)
        self._check(error="孤立服务")
        _write(self.repo, "native.toml", NATIVE)
        _commit(self.repo)
        for text, error in [
            (WORKER.replace('["run"]', "[]"), "actions"),
            (WORKER.split("schemes.")[0], "schemes"),
            (WORKER.replace('"bin"', '"spec"'), "entry.artifact"),
            (WORKER.replace('provider = "worker"', 'provider = "wrong--name"'), "provider"),
            (WORKER + '\n[config]\nfile_artifact="gone"', "config.file_artifact"),
            (WORKER.replace('"worker"', '"different"', 1), "文件名"),
        ]:
            with self.subTest(text=text):
                file.write_text(text)
                self._check(error=error)

    def test_unknown_source_and_traversal(self) -> None:
        """分别检查引用越界和遗漏。"""
        _write(self.repo, "worker.toml", WORKER)
        c = _write(self.repo, "native.toml", NATIVE)
        _commit(self.repo)
        for bad in ("../worker.toml", "lost.toml"):
            c.write_text(NATIVE.replace("worker.toml", bad))
            self._check(error="artifacts.spec.path")

    def test_external_pending_and_pinned(self) -> None:
        """同名仓根文件互不覆盖，按固定提交复用定义。"""
        other = self._external()
        _write(self.repo, "component.toml", ASSETS)
        _write(self.repo, "web/index.html", "")
        _commit(self.repo)
        _write(other, "services/minimal-agent.toml", "broken")
        _commit(other)
        row = self._check()["distributions"]["core-minimal"]
        self.assertEqual(row["pending_components"], ["ghrah-minimal-agent"])
        self.assertEqual(row["pending_definitions"], ["again", "start"])
        self._check("--require-resolved", error="未解析")
        report = self._check("--source", self.mapping, "--require-resolved")
        row = report["distributions"]["core-minimal"]
        self.assertEqual(row["instances"]["start"]["artifact"], "spec")
        self.assertEqual(row["instances"]["again"]["definition"], "minimal-agent")
        self.assertIsNone(row["registered"])
        self.assertEqual(report["sources"][self.url + "@" + self.sha]["commit"], self.sha)
        self.assertEqual(row["access"][0]["sources"]["create"], ["access.0"])

    def test_cross_repository_identity_and_dependencies(self) -> None:
        """拒绝外仓错名、失效路径和未被组合选入的依赖。"""
        ext = self._external()
        old = self.dist.read_text()
        self.dist.write_text(old.replace('manifest="component.toml"', 'manifest="absent.toml"'))
        self._check("--source", self.mapping, error="absent.toml")
        c = ext / "component.toml"
        original = c.read_text()
        for raw, error in [
            (original.replace("ghrah-minimal-agent", "other"), "未交付同名正式组件"),
            (original + '\n[build]\ndepends_on=["missing"]', "build.depends_on"),
            (original + '\n[build]\ndepends_on=["ghrah-core"]', "循环依赖"),
        ]:
            if error == "循环依赖":
                core = self.repo / "ghrah-core.toml"
                core.write_text(core.read_text() + '\n[build]\ndepends_on=["ghrah-minimal-agent"]')
            c.write_text(raw)
            self.dist.write_text(old.replace(self.sha, _commit(ext)))
            self._check("--source", self.mapping, error=error)

    def test_bad_pin_owner_boot_and_legacy(self) -> None:
        """错误提交、交付者、开机选择和旧格式均须定位到引用。"""
        self._external()
        old = self.dist.read_text()
        for key, value, error in [
            (self.sha, "main", "git.commit"),
            (self.sha, self.sha[:8], "git.commit"),
            (self.sha, "a" * 40, "git.commit"),
            ('manifest="component.toml"', 'manifest="../component.toml"', "manifest"),
            ('definition="spec"', 'definition="missing"', "missing"),
            ('component="ghrah-minimal-agent"', 'component="ghrah-core"', "spec"),
            (
                'enabled=["names","core","start"]',
                'enabled=["names","core","tpl"]\n[templates.tpl]\ncomponent="ghrah-core"\ndefinition="main"',
                "boot.enabled",
            ),
        ]:
            with self.subTest(value=value):
                self.dist.write_text(old.replace(key, value))
                self._check("--source", self.mapping, error=error)
        self.dist.write_text(old)
        _write(self.repo, "ghrah-core.toml", 'id="ghrah-core"\nschema=1\n[build]')
        self._check(error="ghrah-core.toml")

    def test_release_and_actual_evidence(self) -> None:
        """用真实双仓构建和模拟回执检验角色、动作、授权及域漂移。"""
        self._external()
        root = self.base / "releases"
        out = root / "different-name"
        subprocess.run(
            [
                PYTHON,
                "-I",
                "-c",
                "from ghrah_toolchain.distribution_build import build_distribution; "
                "from pathlib import Path;import sys;"
                "build_distribution(Path(sys.argv[1]),'HEAD','demo.toml',Path(sys.argv[2]))",
                self.repo,
                out,
            ],
            check=True,
        )
        args = ["--source", self.mapping, "--releases", root]
        self._check(*args, "--release-id", "wrong", error="应仅含发行版")
        self._check(*args, "--release-id", "core-minimal")
        path = out / "runtime-plan.json"
        raw = path.read_bytes()
        plan = json.loads(raw)
        data = {
            "plan_sha256": hashlib.sha256(raw).hexdigest(),
            "services": {},
        }
        for key in plan["boot"]:
            schemes = plan["services"][key]["schemes"]
            data["services"][key] = {
                "domain_id": key,
                "schemes": schemes,
                "handle_names": sorted(schemes),
                "reference_domains": dict.fromkeys(schemes, key),
            }
        receipts = _write(self.base, "registrations.json", json.dumps({plan["id"]: data}))
        report = self._check(*args, "--registrations", receipts)
        self.assertEqual(
            report["distributions"]["core-minimal"]["registered"], ["core", "names", "start"]
        )
        data["services"]["start"]["reference_domains"]["lifecycle"] = "stale"
        receipts.write_text(json.dumps({plan["id"]: data}))
        self._check(*args, "--registrations", receipts, error="reference_domains")
        receipts.write_text(json.dumps({plan["id"]: None}))
        self._check(*args, "--registrations", receipts, error="登记证据")
        receipt = out / "build-receipt.json"
        initial = receipt.read_bytes()
        for field, val in [("requested_commit", "b" * 40), ("dependencies", {"unknown": {}})]:
            changed = json.loads(initial)
            changed["components"]["ghrah-minimal-agent"][field] = val
            receipt.write_text(json.dumps(changed))
            self._check(*args, error=field)
        receipt.write_bytes(initial)
        for field in ("provider", "actions", "access"):
            with self.subTest(field=field):
                plan = json.loads(raw)
                service = plan["services"]["start"]
                if field == "provider":
                    service["provider"] = "other"
                elif field == "actions":
                    service["schemes"]["lifecycle"]["actions"].append("extra")
                else:
                    plan["access"].clear()
                path.write_text(json.dumps(plan))
                self._check(*args, error=field)
        path.write_bytes(raw)
        _write(
            self.repo,
            "services/core-abilities.toml",
            (self.repo / "services/core-abilities.toml").read_text() + "\n# change",
        )
        self._check(*args, error="artifacts.main.path")

    def test_baseline_fields(self) -> None:
        """同一快照应完全一致，改版本应报告对应字段。"""
        _write(self.repo, "worker.toml", WORKER)
        c = _write(self.repo, "native.toml", NATIVE)
        _commit(self.repo)
        self._check()
        baseline = self.base / "base.json"
        self.report.rename(baseline)
        self._check("--baseline", baseline)
        c.write_text(NATIVE.replace("1.0.0", "1.1.0"))
        self._check("--baseline", baseline, error="declaration.version")

    def test_source_digest_covers_legacy_files(self) -> None:
        """让旧清单注释的变化只影响选中该目录的组件。"""
        _write(self.repo, "component.toml", ASSETS + '\n[build]\nsource_inputs=["web"]')
        old = _write(self.repo, "web/old.toml", 'schema=1\nid="old"\n[build]\n')
        _commit(self.repo)
        report = self._check()["sources"]["local"]
        self.assertEqual(report["legacy_inputs"], {"web/old.toml": ["static-web"]})
        before = self.base / "before.json"
        self.report.rename(before)
        old.write_text(old.read_text() + "# changed\n")
        self._check("--baseline", before, error="static-web.source_sha256")
