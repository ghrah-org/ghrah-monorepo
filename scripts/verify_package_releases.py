# SPDX-License-Identifier: Apache-2.0
"""在全新实例目录中离线复装本地发行源，并用每版自己的解释器启动验收。"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from build_package_releases import install_selection
from ghrah_toolchain.distribution_packages import assemble_release
from manifest_release import release_index
from mei.index import Index
from mei.package_allocation import encode_record


def replay(batch: Path) -> None:
    """只运行已由调用者选择的可信本地构建，拒绝覆盖任何先前的验收根。"""
    batch = batch.resolve(strict=True)
    source = batch / "index"
    catalog = Index.load(source)
    if not catalog.binary:
        raise ValueError("需要新格式发行源")
    catalog.verify()
    profiles = release_index(batch / "releases")
    if not profiles or not profiles.keys() <= {e["id"] for e in catalog.entries if not e["yanked"]}:
        raise ValueError("缺少可复装的组合包")
    home = batch / "instances"
    for folder in (home, batch / "observed", batch / "replay"):
        if folder.exists() or folder.is_symlink():
            raise ValueError(f"已有验收目录 {folder}")
    home.mkdir()
    env = dict(os.environ, GHRAH_HOME=str(home), UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never")
    for key in ("GHRAH_MONOREPO_ROOT", "PYTHONPATH", "VIRTUAL_ENV"):
        env.pop(key, None)
    probe = Path(__file__).with_name("probe_package_runtime.py").resolve()
    for name in profiles:
        work = batch / "replay" / name
        work.mkdir(parents=True)
        root, release = work / "root", work / "release"
        receipt = install_selection(source, root, [name], name)
        (work / "install.json").write_bytes(encode_record(receipt))
        assemble_release(root, name, release)
        command = [
            sys.executable,
            "-I",
            "-m",
            "ghrah_toolchain",
            "distro",
            "install",
            name,
            "--release",
            release,
            "--json",
        ]
        with (work / "instance.json").open("wb") as log:
            subprocess.run(command, cwd=work, env=env, stdout=log, check=True, timeout=240)
        generation = home / name / "current"
        interpreter = generation / "env/.venv/bin/python"
        subprocess.run(
            [interpreter, "-I", "-B", probe, generation, batch / "observed" / name],
            cwd=work,
            env=env,
            check=True,
            timeout=150,
        )
        print(name, "复装、引导和停机通过", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path, help="本地可信的发行版批次，验收将执行服务")
    parser.add_argument("--compare-python", type=Path, help="与已经复装的 Python 六版批次逐项对照")
    args = parser.parse_args()
    replay(args.batch)
    if args.compare_python:
        from package_audit import audit_kernel_pair

        result = audit_kernel_pair(args.compare_python.resolve(), args.batch.resolve())
        (args.batch / "kernel-comparison.json").write_text(json.dumps(result, indent=2) + "\n")
