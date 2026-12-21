"""管理宿主的兼容入口；装配与生命周期由 bootstrap 承担。"""

from ghrah.bootstrap.application import (
    SCHEMES,
    run,
)

__all__ = ["SCHEMES", "run"]

if __name__ == "__main__":
    import asyncio

    asyncio.run(run())
