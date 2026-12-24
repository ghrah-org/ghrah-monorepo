# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""独立执行进程：没人调用接口时，任务也能被捡起来跑完。

创建任务仍然走 :meth:`QualityCheckService.create`，它会把任务交给**调用方进程**的
事件循环。那个进程可能随时挂掉。本模块补的是另一半：一个常驻进程反复扫描任务库，
认领心跳过期或持有者已死的任务，在自己的事件循环里执行。

三条边界：

1. **只认领，不越权**：认领走 ``requeue_orphans`` 的 CAS，多个 worker 同时启动也
   只有一个抢到；本进程正在跑的任务不会被自己抢走。
2. **默认接管 ``interrupted``**：优雅关闭会把在跑任务写成 ``interrupted``。worker
   把这类任务一并重新排队，所以"改完配置重启一套服务"不会丢任务；代价是受
   ``max_attempts`` 约束，不会无限重跑。
3. **不改变接口语义**：``create`` 仍然立即返回句柄，查询仍然读任务库。worker 只是
   多了一个执行者。

用法::

    python -m ghrah.subject.quality.worker --root /var/lib/ghrah/quality --interval 5

    python -m ghrah.subject.quality.worker --root /var/lib/ghrah/quality --once
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ghrah.subject.quality.engine.base import CheckEngine
from ghrah.subject.quality.service import QualityCheckService, QualityCheckSettings
from ghrah.subject.quality.store import CheckStore

__all__ = ["DEFAULT_POLL_INTERVAL_S", "QualityWorker", "main"]

logger = logging.getLogger(__name__)

DEFAULT_POLL_INTERVAL_S = 5.0
"""一轮扫描没有认领到任务时，下一次扫描的间隔（秒）。"""


class QualityWorker:
    """常驻执行者：反复扫描任务库，认领并执行遗留任务。

    Args:
        root: 任务存储根目录（绝对路径，必须是创建任务时用的同一个 root）
        settings: 质量检查配置；``None`` 用默认值
        poll_interval_s: 空扫描的间隔（秒）
        include_interrupted: 是否接管 ``interrupted`` 状态的任务
        engine_factory: 引擎工厂（测试注入确定性引擎用）；``None`` 时按端点建 agent 引擎
    """

    def __init__(
        self,
        *,
        root: str | Path,
        settings: QualityCheckSettings | None = None,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        include_interrupted: bool = True,
        engine_factory: Callable[[Any, CheckStore], CheckEngine] | None = None,
    ) -> None:
        self._root = Path(root)
        self._poll_interval_s = max(0.05, poll_interval_s)
        self._include_interrupted = include_interrupted
        self._service = QualityCheckService(
            settings=settings or QualityCheckSettings(),
            engine_factory=engine_factory,
        )

    async def run_once(self) -> int:
        """扫描一次，认领并跑完本轮认领到的任务。

        Returns:
            本轮认领到的任务数
        """

        claimed = await self._service.recover(
            root=self._root,
            include_interrupted=self._include_interrupted,
        )
        if claimed:
            logger.info("认领 %d 个任务，开始执行", claimed)
            await self._service.wait_idle()
        return claimed

    async def run_forever(self) -> None:
        """一直扫描，直到被取消。"""

        logger.info("worker 启动：root=%s 间隔=%.1fs", self._root, self._poll_interval_s)
        while True:
            claimed = await self.run_once()
            if claimed:
                continue
            await asyncio.sleep(self._poll_interval_s)

    async def aclose(self) -> None:
        """取消在跑任务并关闭任务库（幂等）。"""

        await self._service.aclose()


async def _serve(worker: QualityWorker, *, once: bool) -> int:
    """跑 worker，并保证退出时释放资源。"""

    try:
        if once:
            claimed = await worker.run_once()
            logger.info("单次扫描结束：认领 %d 个任务", claimed)
            return 0
        await worker.run_forever()
        return 0
    finally:
        await worker.aclose()


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器。"""

    parser = argparse.ArgumentParser(
        prog="python -m ghrah.subject.quality.worker",
        description="Ability 质量检查的独立执行进程：扫描任务库并执行未完成任务。",
    )
    parser.add_argument("--root", required=True, help="任务存储根目录（绝对路径）")
    parser.add_argument(
        "--interval",
        type=float,
        default=DEFAULT_POLL_INTERVAL_S,
        help=f"空扫描间隔秒数（默认 {DEFAULT_POLL_INTERVAL_S}）",
    )
    parser.add_argument("--concurrency", type=int, default=1, help="同时执行的任务数上限")
    parser.add_argument("--stale-after", type=int, default=1800, help="心跳过期阈值（秒）")
    parser.add_argument("--max-attempts", type=int, default=2, help="最多被恢复重跑几次")
    parser.add_argument("--model-endpoint", default=None, help="显式指定模型端点名")
    parser.add_argument("--agentconf-db", default=None, help="agentconf 配置库路径")
    parser.add_argument(
        "--no-resume-interrupted",
        action="store_true",
        help="不接管 graceful 关闭留下的 interrupted 任务",
    )
    parser.add_argument("--once", action="store_true", help="只扫描一次就退出（CI 用）")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="日志级别",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """命令行入口。

    Returns:
        进程退出码：0 正常，2 参数错误
    """

    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    root = Path(args.root)
    if not root.is_absolute():
        logger.error("--root 必须是绝对路径: %s", root)
        return 2

    worker = QualityWorker(
        root=root,
        settings=QualityCheckSettings(
            default_model_endpoint=args.model_endpoint,
            agentconf_db_path=args.agentconf_db,
            concurrency=args.concurrency,
            stale_after_s=args.stale_after,
            max_attempts=args.max_attempts,
        ),
        poll_interval_s=args.interval,
        include_interrupted=not args.no_resume_interrupted,
    )
    try:
        return asyncio.run(_serve(worker, once=args.once))
    except KeyboardInterrupt:
        logger.info("收到中断，已退出")
        return 0


if __name__ == "__main__":
    sys.exit(main())
