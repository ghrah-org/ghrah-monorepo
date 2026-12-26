# SPDX-License-Identifier: Apache-2.0
"""两端必须独立拒绝同一份损坏或不兼容的交付物。"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PYTHON = [sys.executable, "-I", ROOT / "ghrah-kernel/tests/_kernel_vectors.py"]
NODE = ["node", ROOT / "ghrah-kernel-node/tools/vectors.mjs"]


class VectorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "vectors.json"
        subprocess.run([*PYTHON, "--export", self.path], check=True, capture_output=True)
        self.bundle = json.loads(self.path.read_bytes())
        self.files = {row["name"]: row for row in self.bundle["files"]}

    def check(self, error=None):
        self.path.write_text(json.dumps(self.bundle), encoding="utf-8")
        for command in (PYTHON, NODE):
            with self.subTest(command=command[0]):
                result = subprocess.run(
                    command,
                    cwd=self.path.parent,
                    env=dict(os.environ, GHRAH_KERNEL_VECTORS=str(self.path)),
                    text=True,
                    capture_output=True,
                )
                if error:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stderr)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)

    def replace(self, key, value):
        row = self.files[key]
        row["text"] = json.dumps(value)
        row["sha256"] = hashlib.sha256(row["text"].encode()).hexdigest()

    def test_roundtrip(self):
        self.assertEqual(len(self.files), 8)
        self.assertEqual(
            sum(
                len(json.loads(self.files[k]["text"]))
                for k in ("base", "mapping/e1-vectors", "rpc/e1-vectors")
            ),
            88,
        )
        self.check()

    def test_versions(self):
        for key in ("schema", "version"):
            self.bundle[key] = 999
            self.check("版本 999 不兼容，仅支持 1")
            self.bundle[key] = 1
        for key in ("mapping/contract", "rpc/contract"):
            original = self.files[key].copy()
            self.replace(key, json.loads(original["text"]) | {"version": 999})
            self.check(f"{key} 版本 999 不兼容，仅支持 1")
            self.files[key].update(original)

    def test_files(self):
        self.bundle["files"].append(self.files["base"])
        self.check("样本文件重复")
        self.bundle["files"].pop()
        self.bundle["files"].pop()
        self.check("文件缺失")

    def test_duplicate_frame(self):
        self.replace("rpc/e1-vectors", json.loads(self.files["base"]["text"]))
        self.check("向量名称重复")

    def test_digest_and_mixed_set(self):
        self.files["rpc/cases"]["text"] += " "
        self.check("样本摘要不符")
        self.replace("rpc/cases", {})
        self.check("混用版本")
