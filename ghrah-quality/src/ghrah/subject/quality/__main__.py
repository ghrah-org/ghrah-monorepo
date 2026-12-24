# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""独立 HTTP 服务入口：``python -m ghrah.subject.quality``。

用法::

    python -m ghrah.subject.quality --root /var/lib/ghrah/quality --port 8765

未显式给出的配置沿用 ``QualityHttpConfig.from_env()``：
``GHRAH_QUALITY_ROOT``、``GHRAH_QUALITY_MODEL_ENDPOINT``、
``GHRAH_QUALITY_AGENTCONF_DB`` 与可选的 ``GHRAH_QUALITY_CORS_ORIGINS``。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import replace

import uvicorn
from ghrah.subject.quality.app import create_app
from ghrah.subject.quality.config import QualityHttpConfig

__all__ = ["DEFAULT_HOST", "DEFAULT_PORT", "build_parser", "main"]

logger = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def build_parser() -> argparse.ArgumentParser:
    """构造命令行解析器。"""

    parser = argparse.ArgumentParser(
        prog="python -m ghrah.subject.quality",
        description="Ability 质量检查的独立 HTTP 服务（/api/v1/quality）。",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("GHRAH_QUALITY_HOST", DEFAULT_HOST),
        help=f"监听地址（默认 {DEFAULT_HOST}，可用 GHRAH_QUALITY_HOST 覆盖）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("GHRAH_QUALITY_PORT", str(DEFAULT_PORT))),
        help=f"监听端口（默认 {DEFAULT_PORT}，可用 GHRAH_QUALITY_PORT 覆盖）",
    )
    parser.add_argument("--root", default=None, help="任务存储根目录（覆盖 GHRAH_QUALITY_ROOT）")
    parser.add_argument(
        "--model-endpoint",
        default=None,
        help="默认模型端点名（覆盖 GHRAH_QUALITY_MODEL_ENDPOINT）",
    )
    parser.add_argument(
        "--agentconf-db",
        default=None,
        help="agentconf 受信配置库路径（覆盖 GHRAH_QUALITY_AGENTCONF_DB）",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="日志级别",
    )
    return parser


def _config_from_args(args: argparse.Namespace) -> QualityHttpConfig:
    """合并环境变量与命令行参数，得到 HTTP 层配置。"""

    config = QualityHttpConfig.from_env()
    updates: dict[str, object] = {}
    if args.root is not None:
        updates["root"] = os.path.abspath(os.path.expanduser(args.root))
    if args.model_endpoint is not None:
        updates["model_endpoint"] = args.model_endpoint or None
    if args.agentconf_db is not None:
        updates["agentconf_db_path"] = args.agentconf_db or None
    return replace(config, **updates) if updates else config


def main(argv: list[str] | None = None) -> int:
    """启动独立 HTTP 服务（阻塞直到进程退出）。

    Returns:
        进程退出码；正常停机和 Ctrl+C 返回 0
    """

    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    config = _config_from_args(args)
    app = create_app(config=config)
    logger.info("质量检查服务启动: http://%s:%d（root=%s）", args.host, args.port, config.root)
    try:
        uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level.lower())
    except KeyboardInterrupt:
        logger.info("收到中断，已退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
