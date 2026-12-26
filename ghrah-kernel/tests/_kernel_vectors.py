# SPDX-License-Identifier: Apache-2.0
"""读取自包含协议样本。仅在源码测试未指定交付文件时使用仓内清单。"""

import argparse
import hashlib
import json
import os
from pathlib import Path

# 按逻辑名排序，锁定每个原件的字节，避免混用两批同版本样本。
SET_SHA256 = "37cfa036deb86a2cc8817273f9dc605c12e5ebdd7a12f50c8f063f5ff9e87a54"
MANIFEST = "contracts/kernel/vectors-v1.json"
FRAME_GROUPS = ("base", "mapping/e1-vectors", "rpc/e1-vectors")


def _unique(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON 键重复 {key}")
        result[key] = value
    return result


def source_bundle() -> dict:
    """按仓内清单读取原始 UTF-8 字节，去掉源码位置后交付。"""
    for root in Path(__file__).resolve().parents:
        manifest = root / MANIFEST
        if manifest.is_file():
            data = json.loads(manifest.read_bytes(), object_pairs_hook=_unique)
            for item in data["files"]:
                path = (root / item.pop("source")).resolve(strict=True)
                if not path.is_relative_to(root):
                    raise ValueError("协议样本超出源码目录")
                item["text"] = path.read_bytes().decode("utf-8")
            return data
    raise ValueError("请用 GHRAH_KERNEL_VECTORS 指定向量包")


def _version(name: str, value: object) -> None:
    if type(value) is not int or value != 1:
        raise ValueError(f"{name} 版本 {value} 不兼容，仅支持 1")


def validate(bundle: dict) -> dict:
    """验证版本、内容与跨组名称，返回按逻辑名选择的样本。"""
    _version("归档格式", bundle["schema"])
    _version("向量集", bundle["version"])
    if bundle["profile"] != "mechanism-e1":
        raise ValueError("仅支持 mechanism-e1")
    files = {}
    hashes = {}
    for item in bundle["files"]:
        name = item["name"]
        if name in files:
            raise ValueError(f"样本文件重复 {name}")
        text = item["text"]
        value = json.loads(text, object_pairs_hook=_unique)
        if name in ("mapping/contract", "rpc/contract"):
            _version(name, value["version"])
        digest = hashlib.sha256(text.encode()).hexdigest()
        if digest != item["sha256"]:
            raise ValueError(f"样本摘要不符 {name}")
        files[name] = value
        hashes[name] = digest

    frames = {}
    for group in FRAME_GROUPS:
        for name, frame in files.get(group, {}).items():
            if name in frames:
                raise ValueError(f"向量名称重复 {name}")
            frames[name] = frame
    table = "".join(f"{k} {hashes[k]}\n" for k in sorted(hashes))
    if hashlib.sha256(table.encode()).hexdigest() != SET_SHA256:
        raise ValueError("向量集 v1 文件缺失、多余或混用版本")
    files["frames"] = frames
    return files


def load() -> dict:
    """显式提供的交付文件不可用时直接失败。"""
    if "GHRAH_KERNEL_VECTORS" in os.environ:
        path = Path(os.environ["GHRAH_KERNEL_VECTORS"])
        return validate(json.loads(path.read_bytes(), object_pairs_hook=_unique))
    return validate(source_bundle())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path)
    args = parser.parse_args()
    if args.export:
        bundle = source_bundle()
        assets = validate(bundle)
        with args.export.open("xb") as output:
            output.write((json.dumps(bundle, ensure_ascii=False, indent=2) + "\n").encode())
    else:
        assets = load()
    print("mechanism-e1 v1", len(assets["frames"]), "帧")
