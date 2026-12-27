# SPDX-License-Identifier: Apache-2.0
"""已有桌面的外部启动与修复入口。任何操作均不替换原安装目录。"""

import argparse
import json
import ntpath
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import runtime
from desktop_payload import CONTRACT, sha, stage, target, verify
from desktop_session import Session, original, require_closed, stopped


def _write(path: Path, doc: dict) -> None:
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(json.dumps(doc, ensure_ascii=False, indent=2).encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        if os.name != "nt":
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        Path(name).unlink(missing_ok=True)


def _generation(state: Path) -> str:
    root = state / "instances/desktop"
    path = (root / "current").resolve(strict=True)
    if (
        path.parent != root / "generations"
        or not re.fullmatch(r"plan-[a-f0-9]{20}", path.name)
        or not (path / "runtime-plan.json").is_file()
    ):
        raise ValueError("当前安装代未指向本实例的正式目录")
    return path.name


def _read(state: Path, app: Path, path: Path) -> dict:
    if path.is_symlink() or path.is_junction():
        raise ValueError("桌面回执不能是链接")
    if not path.exists():
        return {
            "schema": 1,
            "original": original(app),
            "history": {},
            "pending": None,
            "active": {"host": None, "base": None, "generation": _generation(state)},
        }
    doc = json.loads(path.read_bytes())
    if doc["schema"] != 1 or doc["original"]["app"] != str(app):
        raise ValueError("桌面回执属于其他安装或格式未知")
    pending = doc["pending"]
    if pending and (pending["before"] != doc["active"] or pending["operation"] in doc["history"]):
        raise ValueError("桌面操作历史不一致，拒绝覆盖")
    return doc


def _arguments(args: argparse.Namespace) -> list[str]:
    params = []
    if args.plan:
        params.extend(["--plan", str(args.plan.resolve(strict=True))])
        for index in args.index:
            params.extend(["--index", str(index.resolve(strict=True))])
    return params


def _plan(state: Path, doc: dict, args: argparse.Namespace) -> tuple[dict, dict]:
    before = doc["active"]
    if _generation(state) != before["generation"]:
        raise ValueError("实例已由其他操作换代，请先核对工具链回执")
    if args.plan:
        candidate = json.loads(args.plan.read_bytes())
        if (
            candidate["system"]["python"] != CONTRACT["python"]
            or candidate["target"].replace("windows-amd64", "windows-x86_64") != target()
            or "ghrah-observer" not in candidate["packages"]
        ):
            raise ValueError("发行计划与本机解释器或桌面不兼容")
    after = before.copy()
    inputs = {}
    size = 0
    for part in ("host", "base"):
        source = getattr(args, part)
        if source:
            path, pin = source
            path = Path(path).absolute()
            after[part] = verify(path, part, pin)
            inputs[part] = path / "payload"
            size += after[part]["size"]
    session = Session(state, args.app, after, inputs)
    status = session.status()
    if status["data"]["state"] not in {"stopped", "running"}:
        raise ValueError("实例状态不稳定，拒绝启动更新")
    if runtime._generation(status) != before["generation"]:
        raise ValueError("工具链回执与当前指针不一致")
    if args.plan and not after["base"]:
        raise ValueError("本地包更新需要支持接管的工具链，请同时提供基础环境")
    preview = session.update(*_arguments(args)) if args.plan else None
    if preview:
        if preview["baseline"]["generation"] != before["generation"]:
            raise ValueError("预览期间活动代发生变化")
        after["generation"] = preview["candidate"]["generation"]
    switch = before["generation"] != after["generation"]
    return {
        "operation": args.operation,
        "before": before,
        "after": after,
        "was_running": status["data"]["state"] == "running",
        "requires_stop": switch,
        "requires_closed_windows": before != after,
        "space_bytes": {"desktop": size, **(preview["space_bytes"] if preview else {})},
        "rollback": preview["rollback"] if switch else "previous-desktop",
        "packages": preview,
    }, inputs


def _finish(path: Path, doc: dict, state: str, receipt: dict | None) -> dict:
    pending = doc["pending"]
    result = {**pending, "state": state, "receipt": receipt}
    updated = {
        **doc,
        "pending": None,
        "active": pending["after" if state == "confirmed" else "before"],
        "history": {**doc["history"], pending["operation"]: result},
    }
    _write(path, updated)
    return result


def _bound(record: dict, receipt: dict) -> None:
    preview = record["packages"]
    if receipt["operation"] != record["operation"] or any(
        receipt[k] != preview[k]
        for k in ("baseline", "candidate", "configuration", "source_sha256")
    ):
        raise ValueError("工具链操作与预览身份不一致，保留两套环境")


def _recover(state: Path, app: Path, path: Path, doc: dict) -> dict:
    record = doc["pending"]
    before, after = record["before"], record["after"]
    key = record["operation"]
    receipt = None
    if record["packages"]:
        latest = state / "instances/desktop/.local-update.json"
        raw = json.loads(latest.read_bytes()) if latest.exists() else None
        if raw and raw["operation"] == key:
            # 宿主损坏也要能调用独立工具链恢复。此处绝不执行候选宿主。
            session = Session(state, app, after, {"host": app})
            receipt = session.update("--operation", key)
            _bound(record, receipt)
            if receipt["state"] == "confirmed":
                # 系统侧已确认，进程在写入桌面确认之前退出。只能向前完成。
                Session(state, app, after).desktop(after["generation"], probe=True)
                return _finish(path, doc, "confirmed", receipt)
            if receipt["state"] not in {"cancelled", "unchanged", "restored"}:
                if receipt["state"] != "before-stop":
                    # 监督者已报告失败时，工具链仍须持锁复核进程、服务端口和数据租约。
                    if session.status()["data"]["state"] != "failed":
                        stopped(session, {before["generation"], after["generation"]})
                receipt = session.update("--operation", key, "--recover")
                _bound(record, receipt)
            if receipt["state"] not in {"cancelled", "unchanged", "restored"}:
                raise ValueError("工具链尚未确认恢复，请保留两代和快照")
        elif raw and raw["state"] not in {"cancelled", "unchanged", "restored", "confirmed"}:
            raise ValueError("存在另一未完成的工具链操作")
    if _generation(state) != before["generation"]:
        raise ValueError("无法确认系统已恢复至原代，拒绝切换桌面")
    previous = Session(state, app, before)
    if record["was_running"]:
        previous.desktop(before["generation"], probe=True)
    else:
        stopped(previous, {before["generation"]})
    return _finish(path, doc, "restored", receipt)


def _apply(
    state: Path, path: Path, doc: dict, args: argparse.Namespace, record: dict, inputs: dict
) -> dict:
    before, after = record["before"], record["after"]
    key = record["operation"]
    if before == after and not args.plan:
        return {**record, "state": "unchanged"}
    require_closed()
    if shutil.disk_usage(state).free < sum(record["space_bytes"].values()):
        raise ValueError("本机剩余空间不足以暂存候选并保留恢复材料")
    for part, directory in inputs.items():
        stage(state, directory.parent, part, after[part])
    session = Session(state, args.app, after)
    session.preflight()
    if args.plan:
        session.check_wheels(args.plan, record["packages"]["candidate"]["requirements_sha256"])
    require_closed()
    if _generation(state) != before["generation"]:
        raise ValueError("预检期间活动代发生变化")
    if args.plan and (state / "instances/desktop/.local-updates" / key).exists():
        raise ValueError("工具链已使用此操作号，请重新选择")
    doc["pending"] = record
    _write(path, doc)
    receipt = None
    try:
        if args.plan:
            params = [*_arguments(args), "--operation", key]
            if sha(args.plan) != record["packages"]["candidate"]["runtime_plan_sha256"]:
                raise ValueError("预览后运行计划发生变化")
            receipt = session.update(*params)
            _bound(record, receipt)
            if receipt["state"] == "before-stop":
                stopped(session, {before["generation"]})
                receipt = session.update(*params)
                _bound(record, receipt)
            expected = "switched" if record["requires_stop"] else "unchanged"
            if receipt["state"] != expected:
                raise ValueError("工具链未确认切换至候选")
        session.desktop(after["generation"], probe=True)
        if record["requires_stop"]:
            receipt = session.update("--operation", key, "--confirm")
            _bound(record, receipt)
            if receipt["state"] != "confirmed":
                raise ValueError("服务尚未确认")
        if _generation(state) != after["generation"]:
            raise ValueError("确认期间活动代发生变化")
        return _finish(path, doc, "confirmed", receipt)
    except Exception as error:
        require_closed()
        result = _recover(state, args.app, path, doc)
        if result["state"] == "confirmed":
            return result
        raise ValueError(f"更新失败，已恢复 {key}，原因 {error}") from error


def run(args: argparse.Namespace) -> dict:
    """串行执行外部启动、检查、更新与未完成操作的恢复。"""
    state = runtime.data_state()
    path = state / "desktop-update.json"
    if not state.is_dir() or state.resolve() != state or args.app.resolve() != args.app:
        raise ValueError("接管需要原安装和已有的独立用户状态目录")
    with runtime._install_lock(state):
        doc = _read(state, args.app, path)
        if args.action == "status":
            return doc
        key = args.operation
        if key and key in doc["history"]:
            result = doc["history"][key]
            if args.action == "apply":
                for part in ("host", "base"):
                    source = getattr(args, part)
                    if source and (result["after"][part] or {}).get("sha256") != source[1]:
                        raise ValueError("操作号已绑定其他桌面制品")
                if args.plan and (
                    not result["packages"]
                    or result["packages"]["candidate"]["runtime_plan_sha256"] != sha(args.plan)
                ):
                    raise ValueError("操作号已绑定其他发行计划")
            return result
        if args.action == "recover":
            if not doc["pending"] or doc["pending"]["operation"] != key:
                raise ValueError("未找到对应的待恢复操作")
            require_closed()
            return _recover(state, args.app, path, doc)
        if doc["pending"]:
            raise ValueError(f"请先恢复桌面操作 {doc['pending']['operation']}")
        if args.action in {"open", "stop"}:
            selection = doc["active"]
            session = Session(state, args.app, selection)
            if args.action == "open":
                session.desktop(selection["generation"], probe=False)
            else:
                require_closed()
                stopped(session, {selection["generation"]})
            return selection
        record, inputs = _plan(state, doc, args)
        if args.action == "preview":
            return record
        return _apply(state, path, doc, args, record, inputs)


def main() -> None:
    """默认预览，只有显式确认文档已保存并关闭时允许更新和恢复。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        nargs="?",
        default="preview",
        choices=["preview", "apply", "recover", "open", "stop", "status"],
    )
    parser.add_argument("--app", type=Path, required=True)
    for part in ("host", "base"):
        parser.add_argument("--" + part, nargs=2, metavar=("DIR", "SHA256"))
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--index", type=Path, action="append", default=[])
    parser.add_argument("--operation")
    parser.add_argument("--saved", action="store_true", help="已保存文档并关闭桌面")
    args = parser.parse_args()
    args.app = args.app.absolute()
    if args.action in {"apply", "recover"}:
        if (
            not args.saved
            or ntpath.isreserved(args.operation or "")
            or not re.fullmatch("[a-z0-9][a-z0-9_-]{0,63}", args.operation or "")
        ):
            parser.error("请先保存文档、关闭窗口，并提供 --saved 和 --operation 操作号")
    elif args.operation:
        parser.error("只有更新或恢复需要操作号")
    if args.index and not args.plan:
        parser.error("--index 需要 --plan")
    if args.action not in {"preview", "apply"} and (args.host or args.base or args.plan):
        parser.error("此操作不能指定新候选")
    os.umask(0o077)
    try:
        print(json.dumps(run(args), ensure_ascii=False, indent=2))
    except subprocess.CalledProcessError as error:
        message = str(error)
        if error.stdout:
            try:
                message = str(json.loads(error.stdout)["diagnostics"])
            except TypeError, ValueError, KeyError:
                pass
        sys.exit(f"桌面操作未完成，请检查回执。{message}")
    except (ValueError, TypeError, OSError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"桌面操作未完成，保留原安装及回执。{error}")


if __name__ == "__main__":
    main()
