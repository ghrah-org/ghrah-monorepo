"""Service 依赖的外部能力端口；适配器实现这些协议，Service 只认识它们。"""

from ghrah.ports.executor import (
    DefinitionReaderPort,
    ExecutorCatalogPort,
    ExecutorPortError,
    ExecutorRuntimePort,
    ExecutorWaitTimeoutError,
)

__all__ = [
    "DefinitionReaderPort",
    "ExecutorCatalogPort",
    "ExecutorPortError",
    "ExecutorRuntimePort",
    "ExecutorWaitTimeoutError",
]
