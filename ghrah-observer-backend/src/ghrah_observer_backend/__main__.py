# SPDX-FileCopyrightText: 2026 chenxya <chenxya@ghrah.org>
#
# SPDX-License-Identifier: Apache-2.0

"""运行 Observer Provider 与同源 HTTP 入口。"""

import asyncio

from .bootstrap.lifecycle import run

if __name__ == "__main__":
    asyncio.run(run())
